"""高德 Web 服务封装：地理编码 / POI 搜索 / 路径规划 / 天气查询。

设计要点：
- live 模式：httpx 调用高德 Web 服务（v3），带 tenacity 重试与文件缓存（cache/amap/）；
- mock 模式：确定性模拟数据，离线演示 / 单元测试 / 评测用（天气为合成数据，不用于真实出行）；
- 降级：route 失败时用直线距离 × 系数估算并标注 source="estimate"；
        天气超出预报范围返回 available=False，绝不编造；
        geocode / search_pois 失败返回 ok=False 与错误原因。
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from tenacity import Retrying, stop_after_attempt, wait_exponential

from agent.config import get_settings
from agent.dates import today as base_today
from tools.attractions import find_attractions, load_attractions, normalize_city

AMAP_BASE = "https://restapi.amap.com"

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "北京": (116.4074, 39.9042),
    "西安": (108.9398, 34.3416),
    "呼和浩特": (111.7492, 40.8424),
    "大连": (121.6147, 38.9140),
    "沈阳": (123.4315, 41.8057),
}

GEO_ADCODE: dict[str, str] = {
    "北京": "110000",
    "西安": "610100",
    "呼和浩特": "150100",
    "大连": "210200",
    "沈阳": "210100",
}
GEO_CITYCODE: dict[str, str] = {"北京": "010", "西安": "029", "呼和浩特": "0471", "大连": "0411", "沈阳": "024"}

MODE_ALIASES = {
    "walking": "walking", "步行": "walking", "walk": "walking",
    "transit": "transit", "公交": "transit", "地铁": "transit", "公共交通": "transit", "bus": "transit",
    "driving": "driving", "驾车": "driving", "打车": "driving", "自驾": "driving", "taxi": "driving", "drive": "driving",
}

_RAIN_MARKS = ("雨", "雪", "雷", "冰雹")

_RETRYABLE_INFOCODES = {"10004", "10014", "10019", "10020", "10021"}
_RETRYABLE_HTTP = {429, 500, 502, 503, 504}


class AmapError(RuntimeError):
    def __init__(self, message: str, infocode: str | None = None):
        super().__init__(message)
        self.infocode = infocode

    @property
    def retryable(self) -> bool:
        return str(self.infocode) in _RETRYABLE_INFOCODES if self.infocode else False


# --------------------------------------------------------------------------
# 缓存
# --------------------------------------------------------------------------
def _cache_dir() -> Path:
    d = get_settings().cache_dir / "amap"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_key(path: str, params: dict[str, Any]) -> str:
    clean = {k: v for k, v in params.items() if k != "key" and v is not None}
    raw = path + "?" + json.dumps(clean, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _cache_get(path: str, params: dict[str, Any], ttl_hours: float) -> dict[str, Any] | None:
    f = _cache_dir() / f"{_cache_key(path, params)}.json"
    if not f.exists():
        return None
    try:
        obj = json.loads(f.read_text(encoding="utf-8"))
        if time.time() - float(obj.get("fetched_at", 0)) <= ttl_hours * 3600:
            data = obj.get("data")
            if isinstance(data, dict) and data.get("status") == "1":
                return data
    except (OSError, ValueError, TypeError):
        return None
    return None


def _cache_set(path: str, params: dict[str, Any], data: dict[str, Any]) -> None:
    f = _cache_dir() / f"{_cache_key(path, params)}.json"
    try:
        payload = {"path": path, "params": {k: v for k, v in params.items() if k != "key"}, "fetched_at": time.time(), "data": data}
        f.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _amap_get(path: str, params: dict[str, Any], ttl_hours: float) -> tuple[dict[str, Any], bool]:
    """调用高德 GET 接口，带缓存与重试。返回 (data, from_cache)。"""
    cfg = get_settings()
    if not cfg.amap_ready():
        raise AmapError("未配置高德 AMAP_API_KEY")
    cached = _cache_get(path, params, ttl_hours)
    if cached is not None:
        return cached, True

    full_params = dict(params)
    full_params["key"] = cfg.amap_api_key
    full_params.setdefault("output", "JSON")

    def _once() -> dict[str, Any]:
        with httpx.Client(base_url=AMAP_BASE, timeout=cfg.amap_timeout) as client:
            resp = client.get(path, params=full_params)
            if resp.status_code in _RETRYABLE_HTTP:
                raise AmapError(f"HTTP {resp.status_code}", infocode=str(resp.status_code))
            if resp.status_code >= 400:
                raise AmapError(f"HTTP {resp.status_code}")
            data = resp.json()
        if str(data.get("status")) != "1":
            raise AmapError(f"高德返回错误：{data.get('info')}（infocode={data.get('infocode')}）", infocode=str(data.get("infocode") or ""))
        return data

    def _should_retry(exc: BaseException) -> bool:
        if isinstance(exc, httpx.TransportError):
            return True
        if isinstance(exc, AmapError) and exc.infocode:
            if exc.retryable:
                return True
            return exc.infocode.isdigit() and int(exc.infocode) in _RETRYABLE_HTTP
        return False

    data: dict[str, Any] = {}
    for attempt in Retrying(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=3),
        retry=_should_retry,
        reraise=True,
    ):
        with attempt:
            data = _once()
    _cache_set(path, params, data)
    return data, False


# --------------------------------------------------------------------------
# 工具函数：geocode
# --------------------------------------------------------------------------
def _split_loc(loc: str | None) -> tuple[float | None, float | None]:
    if not loc or "," not in loc:
        return None, None
    try:
        lng, lat = loc.split(",", 1)
        return float(lng), float(lat)
    except ValueError:
        return None, None


def geocode(address: str, city: str | None = None, mode: str | None = None) -> dict[str, Any]:
    """地理编码：地址/地名 → 经纬度候选。

    返回 {"ok": bool, "candidates": [{"name","lng","lat","city","adcode","formatted_address","level"}], "best": {...}|None, ...}
    """
    addr = (address or "").strip()
    if not addr:
        return {"ok": False, "error": "address 不能为空", "candidates": [], "best": None}
    m = (mode or get_settings().effective_amap_mode()).lower()
    if m == "mock":
        return _mock_geocode(addr, city)
    params: dict[str, Any] = {"address": addr}
    if city:
        params["city"] = normalize_city(city)
    try:
        data, from_cache = _amap_get("/v3/geocode/geo", params, get_settings().cache_ttl_other_h)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"地理编码失败：{e}", "candidates": [], "best": None, "degraded": True}
    cands: list[dict[str, Any]] = []
    for g in data.get("geocodes") or []:
        lng, lat = _split_loc(g.get("location"))
        if lng is None:
            continue
        cands.append({
            "name": g.get("formatted_address") or addr,
            "lng": lng,
            "lat": lat,
            "city": g.get("city") or "",
            "adcode": g.get("adcode") or "",
            "formatted_address": g.get("formatted_address") or "",
            "level": g.get("level") or "",
        })
    cands = cands[:5]
    if not cands:
        return {"ok": False, "error": f"高德未检索到「{addr}」的坐标，请尝试更完整的地址或换一个地名", "candidates": [], "best": None, "from_cache": from_cache}
    return {"ok": True, "candidates": cands, "best": cands[0], "from_cache": from_cache, "source": "amap"}


# --------------------------------------------------------------------------
# 工具函数：search_pois
# --------------------------------------------------------------------------
def search_pois(
    city: str,
    keyword: str,
    types: str | None = None,
    limit: int = 8,
    location: str | None = None,
    radius: int | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """高德 POI 关键字/周边搜索。返回 {"ok", "pois":[{name,category,type,address,lng,lat,city,area}], "count"}"""
    c = normalize_city(city)
    kw = (keyword or "").strip()
    if not c or not kw:
        return {"ok": False, "error": "city 与 keyword 均不能为空", "pois": [], "count": 0}
    limit = max(1, min(int(limit or 8), 20))
    m = (mode or get_settings().effective_amap_mode()).lower()
    if m == "mock":
        return _mock_search_pois(c, kw, limit, location)
    try:
        if location:
            params: dict[str, Any] = {"location": location, "keywords": kw, "offset": limit, "page": 1, "extensions": "base"}
            if types:
                params["types"] = types
            params["radius"] = int(radius or 3000)
            data, from_cache = _amap_get("/v3/place/around", params, get_settings().cache_ttl_other_h)
            raw = data.get("pois") or []
        else:
            params = {"keywords": kw, "city": c, "offset": limit, "page": 1, "extensions": "base"}
            if types:
                params["types"] = types
            data, from_cache = _amap_get("/v3/place/text", params, get_settings().cache_ttl_other_h)
            raw = data.get("pois") or []
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"POI 搜索失败：{e}", "pois": [], "count": 0, "degraded": True}
    pois: list[dict[str, Any]] = []
    for p in raw:
        lng, lat = _split_loc(p.get("location"))
        if lng is None or not p.get("name"):
            continue
        t = str(p.get("type") or "")
        pois.append({
            "name": p.get("name"),
            "category": t.split(";")[0] if t else "",
            "type": t,
            "address": p.get("address") if isinstance(p.get("address"), str) else "",
            "lng": lng,
            "lat": lat,
            "city": p.get("cityname") or c,
            "area": p.get("adname") or "",
            "tel": p.get("tel") if isinstance(p.get("tel"), str) else "",
        })
    return {"ok": True, "pois": pois[:limit], "count": len(pois[:limit]), "from_cache": from_cache, "source": "amap"}


# --------------------------------------------------------------------------
# 工具函数：route
# --------------------------------------------------------------------------
def _haversine_km(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _parse_lnglat(s: str | None) -> tuple[float, float] | None:
    if not s or "," not in s:
        return None
    try:
        a, b = s.split(",", 1)
        return float(a), float(b)
    except ValueError:
        return None


def _estimate_route(origin: str, destination: str, mode: str, reason: str = "") -> dict[str, Any]:
    o, d = _parse_lnglat(origin), _parse_lnglat(destination)
    if not o or not d:
        return {"ok": False, "error": "origin/destination 需为 'lng,lat' 格式", "mode": mode}
    straight = _haversine_km(o[0], o[1], d[0], d[1])
    factor = {"walking": 1.25, "transit": 1.35, "driving": 1.3}[mode]
    dist_m = round(straight * factor * 1000)
    if mode == "walking":
        minutes = dist_m / 1000 / 4.5 * 60
    elif mode == "transit":
        minutes = dist_m / 1000 / 18 * 60 + 8
    else:
        minutes = dist_m / 1000 / 25 * 60 + 3
    return {
        "ok": True,
        "mode": mode,
        "distance_m": int(dist_m),
        "duration_min": round(minutes, 1),
        "cost_yuan": 2.0 if mode == "transit" else (round(dist_m / 1000 * 2.2, 1) if mode == "driving" else 0.0),
        "summary": f"直线距离约 {straight:.1f} km，按系数 {factor} 估算（{reason or '估算模式'}）",
        "source": "estimate",
        "degraded": True,
    }


def route(origin: str, destination: str, mode: str = "transit", city: str | None = None, cityd: str | None = None, mode_override: str | None = None) -> dict[str, Any]:
    """路径规划：origin/destination 为 'lng,lat'。mode: walking / transit / driving。

    返回 {"ok","mode","distance_m","duration_min","cost_yuan","summary","source"}
    """
    md = MODE_ALIASES.get(str(mode or "transit").strip().lower(), None) or MODE_ALIASES.get(str(mode or "").strip(), "transit")
    o, d = _parse_lnglat(origin), _parse_lnglat(destination)
    if not o or not d:
        return {"ok": False, "error": "origin/destination 需为 'lng,lat' 格式，请先用 geocode 获取坐标", "mode": md}
    m = (mode_override or get_settings().effective_amap_mode()).lower()
    if m == "mock":
        return _mock_route(origin, destination, md)
    cfg = get_settings()
    try:
        if md == "walking":
            data, from_cache = _amap_get("/v3/direction/walking", {"origin": origin, "destination": destination}, cfg.cache_ttl_other_h)
            paths = (data.get("route") or {}).get("paths") or []
            if not paths:
                raise AmapError("未返回步行路径")
            p = paths[0]
            return {
                "ok": True, "mode": "walking",
                "distance_m": int(float(p.get("distance") or 0)),
                "duration_min": round(float(p.get("duration") or 0) / 60, 1),
                "cost_yuan": 0.0,
                "summary": f"步行约 {int(float(p.get('distance') or 0)) / 1000:.1f} km",
                "source": "amap", "from_cache": from_cache,
            }
        if md == "driving":
            data, from_cache = _amap_get("/v3/direction/driving", {"origin": origin, "destination": destination, "extensions": "base"}, cfg.cache_ttl_other_h)
            paths = (data.get("route") or {}).get("paths") or []
            if not paths:
                raise AmapError("未返回驾车路径")
            p = paths[0]
            dist = int(float(p.get("distance") or 0))
            return {
                "ok": True, "mode": "driving", "distance_m": dist,
                "duration_min": round(float(p.get("duration") or 0) / 60, 1),
                "cost_yuan": round(float((p.get("taxi_cost") or p.get("tolls") or 0) or 0), 1),
                "summary": f"驾车约 {dist / 1000:.1f} km，收费约 {p.get('taxi_cost') or p.get('tolls') or 0} 元",
                "source": "amap", "from_cache": from_cache,
            }
        # transit
        city_n, cityd_n = normalize_city(city), normalize_city(cityd)
        params = {
            "origin": origin, "destination": destination,
            "city": GEO_CITYCODE.get(city_n, city_n or "010"),
            "cityd": GEO_CITYCODE.get(cityd_n, cityd_n or city_n or "010"),
            "strategy": 0,
        }
        data, from_cache = _amap_get("/v3/direction/transit/integrated", params, cfg.cache_ttl_other_h)
        transits = (data.get("route") or {}).get("transits") or []
        if not transits:
            raise AmapError("未返回公交路径")
        t = transits[0]
        names: list[str] = []
        for seg in t.get("segments") or []:
            bus = seg.get("bus") or {}
            bl = bus.get("buslines") or []
            if bl:
                names.append(str(bl[0].get("name") or ""))
            if seg.get("railway"):
                rw = seg["railway"]
                names.append(str(rw.get("name") or "城际铁路"))
            if seg.get("taxi"):
                names.append("打车")
        cost_raw = t.get("cost")
        try:
            cost = float(cost_raw) if cost_raw not in (None, "", []) else None
        except (TypeError, ValueError):
            cost = None
        dist = int(float(t.get("distance") or 0))
        dur = round(float(t.get("duration") or 0) / 60, 1)
        summary = "→".join([n for n in names if n]) or "公交/地铁"
        if len(summary) > 60:
            summary = summary[:60] + "…"
        return {
            "ok": True, "mode": "transit", "distance_m": dist, "duration_min": dur,
            "cost_yuan": cost, "summary": f"公共交通：{summary}，约 {dur:.0f} 分钟",
            "transfer_count": len([n for n in names if n]), "source": "amap", "from_cache": from_cache,
        }
    except Exception as e:  # noqa: BLE001
        return _estimate_route(origin, destination, md, reason=f"高德路线查询失败，已降级估算：{e}")


# --------------------------------------------------------------------------
# 工具函数：get_weather
# --------------------------------------------------------------------------
def _is_rainy(*weathers: str | None) -> bool:
    return any(any(mark in (w or "") for mark in _RAIN_MARKS) for w in weathers)


def _norm_dates(dates: list[str] | str | None) -> list[str]:
    if dates is None:
        return []
    if isinstance(dates, str):
        dates = [d.strip() for d in dates.replace("，", ",").split(",") if d.strip()]
    out: list[str] = []
    for d in dates:
        s = str(d).strip()
        if not s:
            continue
        try:
            out.append(datetime.strptime(s[:10].replace("/", "-"), "%Y-%m-%d").date().isoformat())
        except ValueError:
            continue
    return list(dict.fromkeys(out))


def get_weather(city: str, dates: list[str] | str, mode: str | None = None) -> dict[str, Any]:
    """天气查询（实况 + 预报）。超出预报范围的日期返回 available=False，不编造。"""
    c = normalize_city(city)
    ds = _norm_dates(dates)
    if not c:
        return {"ok": False, "available": False, "error": "city 不能为空", "forecasts": {}, "unavailable_dates": ds}
    m = (mode or get_settings().effective_amap_mode()).lower()
    if m == "mock":
        return _mock_weather(c, ds)
    cfg = get_settings()
    adcode = GEO_ADCODE.get(c)
    if not adcode:
        g = geocode(c, mode="live")
        if g.get("ok") and g["best"].get("adcode"):
            adcode = g["best"]["adcode"]
    if not adcode:
        return {"ok": False, "available": False, "error": f"无法确定「{c}」的 adcode，无法查询天气", "forecasts": {}, "unavailable_dates": ds}
    forecasts: dict[str, Any] = {}
    live: dict[str, Any] | None = None
    notes: list[str] = []
    try:
        data, _ = _amap_get("/v3/weather/weatherInfo", {"city": adcode, "extensions": "all"}, cfg.cache_ttl_weather_h)
        casts = ((data.get("forecasts") or [{}])[0]).get("casts") or []
        for cast in casts:
            d = str(cast.get("date") or "")
            if not d:
                continue
            forecasts[d] = {
                "date": d,
                "week": cast.get("week"),
                "day_weather": cast.get("dayweather"),
                "night_weather": cast.get("nightweather"),
                "day_temp": _to_int(cast.get("daytemp")),
                "night_temp": _to_int(cast.get("nighttemp")),
                "wind": f"{cast.get('daywind') or ''}风 {cast.get('daypower') or ''}级".strip(),
                "is_rainy": _is_rainy(cast.get("dayweather"), cast.get("nightweather")),
            }
        base = base_today(cfg.eval_base_date).isoformat()
        if not ds or base in ds:
            try:
                ldata, _ = _amap_get("/v3/weather/weatherInfo", {"city": adcode, "extensions": "base"}, cfg.cache_ttl_weather_h)
                lives = ldata.get("lives") or []
                if lives:
                    lv = lives[0]
                    live = {
                        "weather": lv.get("weather"),
                        "temperature": _to_int(lv.get("temperature")),
                        "wind": f"{lv.get('winddirection') or ''}风 {lv.get('windpower') or ''}级".strip(),
                        "humidity": lv.get("humidity"),
                        "reporttime": lv.get("reporttime"),
                    }
            except Exception as e:  # noqa: BLE001
                notes.append(f"实况天气获取失败：{e}")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "available": False, "error": f"天气查询失败：{e}", "forecasts": {}, "unavailable_dates": ds, "degraded": True}
    if ds:
        forecasts = {d: fc for d, fc in forecasts.items() if d in ds}
    unavailable = [d for d in ds if d not in forecasts]
    covered = [d for d in ds if d in forecasts]
    available = bool(covered) if ds else bool(forecasts)
    if unavailable:
        notes.append(f"{'、'.join(unavailable)} 超出高德天气预报覆盖范围（约未来 3–4 天），未获取预报，不编造天气")
    if not available:
        notes.append("请求日期均无天气预报，行程中将标注「未获取预报」")
    return {
        "ok": True, "city": c, "adcode": adcode, "today": base_today(cfg.eval_base_date).isoformat(),
        "live": live, "forecasts": forecasts, "available": available,
        "unavailable_dates": unavailable, "notes": notes, "source": "amap",
    }


def _to_int(v: Any) -> int | None:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# Mock 实现（确定性、离线）
# --------------------------------------------------------------------------
def _attraction_to_candidate(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": rec["name"], "lng": rec["lng"], "lat": rec["lat"], "city": rec["city"],
        "adcode": GEO_ADCODE.get(rec["city"], ""),
        "formatted_address": f"{rec['city']}{rec['area']} {rec['name']}（模拟数据）",
        "level": "模拟数据",
    }


def _mock_geocode(address: str, city: str | None) -> dict[str, Any]:
    c = normalize_city(city)
    cands: list[dict[str, Any]] = []
    if address in CITY_CENTERS or normalize_city(address) in CITY_CENTERS:
        key = address if address in CITY_CENTERS else normalize_city(address)
        lng, lat = CITY_CENTERS[key]
        cands.append({"name": key, "lng": lng, "lat": lat, "city": key, "adcode": GEO_ADCODE[key], "formatted_address": f"{key}（模拟数据）", "level": "城市"})
    for rec in load_attractions():
        if c and rec["city"] != c:
            continue
        if address == rec["name"] or address in rec["name"] or rec["name"] in address or (normalize_city(address) and normalize_city(address) in rec["name"]):
            cands.append(_attraction_to_candidate(rec))
    if not cands and c in CITY_CENTERS:
        lng, lat = CITY_CENTERS[c]
        cands.append({"name": f"{c}{address}", "lng": lng, "lat": lat, "city": c, "adcode": GEO_ADCODE[c], "formatted_address": f"{c}{address}（模拟数据）", "level": "模拟数据"})
    if not cands:
        return {"ok": False, "error": f"模拟模式下未找到「{address}」，请尝试内置城市或景点名", "candidates": [], "best": None, "source": "mock"}
    return {"ok": True, "candidates": cands[:5], "best": cands[0], "source": "mock", "from_cache": False}


def _mock_search_pois(c: str, kw: str, limit: int, location: str | None) -> dict[str, Any]:
    recs = find_attractions(c, keyword=kw, limit=limit)
    if not recs:
        return {"ok": True, "pois": [], "count": 0, "source": "mock", "note": f"模拟模式：本地景点库中未找到与「{kw}」相关的 POI（模拟模式不发起真实网络检索）"}
    pois = [{
        "name": r["name"], "category": r["category"], "type": f"{r['category']};（模拟）", "address": f"{c}{r['area']}",
        "lng": r["lng"], "lat": r["lat"], "city": c, "area": r["area"], "tel": "",
    } for r in recs]
    return {"ok": True, "pois": pois, "count": len(pois), "source": "mock", "from_cache": False}


def _mock_route(origin: str, destination: str, md: str) -> dict[str, Any]:
    return _estimate_route(origin, destination, md, reason="模拟数据")


def _mock_weather(c: str, ds: list[str]) -> dict[str, Any]:
    cfg = get_settings()
    base = base_today(cfg.eval_base_date)
    # 合成天气：基准日起 offset 0..3 → 晴 / 多云 / 小雨 / 阴（用于离线演示雨天重排）
    plan = [
        ("晴", "晴", 0, 0, "西北风", "3"),
        ("多云", "多云", 1, -2, "北风", "3"),
        ("小雨", "小雨", 0, -3, "东北风", "3"),
        ("阴", "多云", -1, -5, "西北风", "4"),
    ]
    mean_amp = {"北京": (14.0, 15.0), "西安": (15.0, 14.0), "呼和浩特": (8.0, 16.0)}
    mean, amp = mean_amp.get(c, (14.0, 12.0))
    forecasts: dict[str, Any] = {}
    live = None
    for i in range(4):
        d = base + timedelta(days=i)
        m = d.month
        day_high = round(mean + amp * math.cos(2 * math.pi * (m - 7) / 12))
        dayw, nightw, _, _, wind, power = plan[i]
        forecasts[d.isoformat()] = {
            "date": d.isoformat(),
            "week": "星期" + "一二三四五六日"[d.weekday()],
            "day_weather": dayw,
            "night_weather": nightw,
            "day_temp": day_high,
            "night_temp": day_high - 7,
            "wind": f"{wind} {power}级",
            "is_rainy": _is_rainy(dayw, nightw),
        }
        if i == 0:
            live = {"weather": dayw, "temperature": round(day_high - 2), "wind": f"{wind} {power}级", "humidity": "45", "reporttime": d.isoformat() + " 08:00:00"}
    if ds:
        forecasts = {d: fc for d, fc in forecasts.items() if d in ds}
    unavailable = [d for d in ds if d not in forecasts]
    covered = [d for d in ds if d in forecasts]
    notes = []
    if unavailable:
        notes.append(f"{'、'.join(unavailable)} 超出预报范围（模拟数据仅覆盖 {base.isoformat()} 起 4 天），未获取预报")
    return {
        "ok": True, "city": c, "adcode": GEO_ADCODE.get(c, ""), "today": base.isoformat(),
        "live": live, "forecasts": forecasts, "available": bool(covered) if ds else True,
        "unavailable_dates": unavailable, "notes": notes, "source": "mock",
    }


def summarize_weather(w: dict[str, Any] | None) -> str:
    """给模型 / 界面看的天气摘要文本。"""
    if not w:
        return "未查询天气"
    if not w.get("ok", True):
        return f"天气查询失败：{w.get('error')}"
    parts = []
    lv = w.get("live")
    if lv:
        parts.append(f"实况：{lv.get('weather')} {lv.get('temperature')}℃ {lv.get('wind')}")
    for d, f in (w.get("forecasts") or {}).items():
        parts.append(f"{d}：{f.get('day_weather')} {f.get('night_temp')}~{f.get('day_temp')}℃ {f.get('wind')}{'（有降水）' if f.get('is_rainy') else ''}")
    if w.get("unavailable_dates"):
        parts.append(f"{'、'.join(w['unavailable_dates'])} 未获取预报（超出预报范围，未编造）")
    return "；".join(parts) if parts else "无可用天气数据"
