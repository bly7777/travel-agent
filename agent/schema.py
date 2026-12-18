"""工具 JSON Schema（手写，保证各家 OpenAI 兼容模型通用）+ 参数校验模型。"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

_MODE_ALIASES = {
    "walking": "walking", "步行": "walking", "walk": "walking",
    "transit": "transit", "公交": "transit", "地铁": "transit", "公共交通": "transit", "bus": "transit",
    "driving": "driving", "驾车": "driving", "打车": "driving", "自驾": "driving", "drive": "driving", "taxi": "driving",
}


def _norm_mode(v: Any) -> str:
    s = str(v or "transit").strip()
    return _MODE_ALIASES.get(s.lower(), _MODE_ALIASES.get(s, "transit"))


# ==========================================================================
# 工具参数模型
# ==========================================================================
class GeocodeArgs(BaseModel):
    address: str = Field(..., min_length=1, description="要编码的地名/地址，如 '西安' 或 '秦始皇兵马俑博物馆'")
    city: str | None = Field(None, description="限定城市名，如 '西安'（可选）")


class SearchPoisArgs(BaseModel):
    city: str = Field(..., min_length=1)
    keyword: str = Field(..., min_length=1)
    types: str | None = None
    limit: int = Field(8, ge=1, le=20)
    location: str | None = Field(None, description="可选，'lng,lat'，给出则按周边搜索")
    radius: int | None = Field(None, ge=100, le=50000)


class RouteArgs(BaseModel):
    origin: str = Field(..., description="起点坐标 'lng,lat'（先用 geocode 获取）")
    destination: str = Field(..., description="终点坐标 'lng,lat'")
    mode: str = Field("transit", description="walking / transit / driving")
    city: str | None = Field(None, description="公交模式下起点所在城市")
    cityd: str | None = Field(None, description="公交模式下终点所在城市（跨城时填）")

    @field_validator("mode", mode="before")
    @classmethod
    def _v_mode(cls, v: Any) -> str:
        return _norm_mode(v)

    @field_validator("origin", "destination")
    @classmethod
    def _v_lnglat(cls, v: str) -> str:
        s = str(v).strip()
        if not re.fullmatch(r"-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?", s):
            raise ValueError("坐标格式应为 'lng,lat'，例如 '108.9500,34.2220'")
        return s.replace(" ", "")


class GetWeatherArgs(BaseModel):
    city: str = Field(..., min_length=1)
    dates: list[str] = Field(..., min_length=1, description="需要查询的日期列表（YYYY-MM-DD）")

    @field_validator("dates", mode="before")
    @classmethod
    def _v_dates(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            return [x.strip() for x in re.split(r"[,，\s]+", v) if x.strip()]
        return v


class FindAttractionsArgs(BaseModel):
    city: str = Field(..., min_length=1)
    keyword: str | None = Field(None, description="关键词（名称/类别/标签/片区/备注 任一命中即可）")
    category: str | None = Field(None, description="类别，如 博物馆 / 自然 / 美食街区")
    max_price: float | None = Field(None, ge=0, description="最高门票（元）")
    tags: list[str] | None = Field(None, description="必须包含的标签")
    indoor: Literal["室内", "室外", "半室外"] | None = None
    limit: int = Field(15, ge=1, le=40)


class Party(BaseModel):
    model_config = ConfigDict(extra="ignore")
    adults: int = Field(1, ge=0, le=30)
    children: int = Field(0, ge=0, le=30)
    elderly: int = Field(0, ge=0, le=30)


class CalcBudgetArgs(BaseModel):
    city: str
    origin: str | None = None
    days: int = Field(..., ge=1, le=30)
    party: Party = Field(default_factory=Party)
    tickets_per_person: float = Field(0.0, ge=0, description="单人门票合计（元），由景点票价相加得到")
    limit: float | None = Field(None, ge=0, description="预算上限（元）")
    transport_roundtrip: float | None = Field(None, ge=0, description="往返大交通总花费（用户给定才填）")
    hotel_per_night: float | None = Field(None, ge=0)
    food_per_person_day: float | None = Field(None, ge=0)
    local_transport_per_person_day: float | None = Field(None, ge=0)


# ==========================================================================
# 行程结构模型
# ==========================================================================
def _check_iso_date(v: str) -> str:
    s = str(v).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    try:
        from datetime import date as _d

        _d.fromisoformat(s)
    except ValueError as e:
        raise ValueError(f"非法日期：{s}") from e
    return s


def _check_hhmm(v: Any) -> str | None:
    if v in (None, ""):
        return None
    s = str(v).strip()
    m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", s)
    if not m:
        raise ValueError("时间格式应为 HH:MM，如 '09:00'")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError("时间超出范围")
    return f"{h:02d}:{mi:02d}"


class TransportInfo(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    mode: str = "步行"
    from_: str | None = Field(None, alias="from")
    minutes: float = Field(0.0, ge=0, le=600)

    @field_validator("minutes", mode="before")
    @classmethod
    def _v_min(cls, v: Any) -> float:
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0


class PlanItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    slot: str = Field(..., min_length=1, description="上午/午餐/下午/晚餐/晚上/全天")
    name: str = Field(..., min_length=1)
    duration_h: float = Field(..., gt=0, le=16)
    start_time: str | None = None
    ticket: float = Field(0.0, ge=0)
    indoor: bool | None = None
    transport: TransportInfo | None = None
    note: str | None = None

    @field_validator("start_time", mode="before")
    @classmethod
    def _v_time(cls, v: Any) -> str | None:
        return _check_hhmm(v)

    @field_validator("duration_h", "ticket", mode="before")
    @classmethod
    def _v_num(cls, v: Any) -> float:
        try:
            return float(v)
        except (TypeError, ValueError) as e:
            raise ValueError("应为数字") from e

    @field_validator("slot", "name", mode="before")
    @classmethod
    def _v_str(cls, v: Any) -> str:
        return str(v).strip()


class DayPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date: str
    weather: str | None = None
    items: list[PlanItem] = Field(..., min_length=1)
    rain_plan: str = ""
    note: str | None = None

    @field_validator("date", mode="before")
    @classmethod
    def _v_date(cls, v: Any) -> str:
        return _check_iso_date(v)

    @field_validator("rain_plan", mode="before")
    @classmethod
    def _v_rain(cls, v: Any) -> str:
        return str(v or "").strip()


class Itinerary(BaseModel):
    model_config = ConfigDict(extra="ignore")
    city: str | None = None
    origin: str | None = None
    start_date: str | None = None
    days: int | None = None
    party: Party | None = None
    budget_limit: float | None = None
    days_plan: list[DayPlan] = Field(..., min_length=1)
    notes: str | None = None

    @field_validator("start_date", mode="before")
    @classmethod
    def _v_start(cls, v: Any) -> str | None:
        if v in (None, ""):
            return None
        return _check_iso_date(v)

    @model_validator(mode="after")
    def _check(self) -> "Itinerary":
        if len(self.days_plan) > 15:
            raise ValueError("days_plan 天数过多（最多 15 天）")
        return self


# ==========================================================================
# OpenAI Function Calling 工具描述（顺序固定，配合前缀缓存）
# ==========================================================================
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "geocode",
            "description": "地理编码：把城市名或地名/地址转换为经纬度坐标（lng,lat）。规划开始时先用它确认目的地城市中心坐标；调用 route 前必须先用它或本地景点库拿到坐标。",
            "parameters": {
                "type": "object",
                "properties": {
                    "address": {"type": "string", "description": "地名或地址，如 '西安'、'西安城墙'"},
                    "city": {"type": "string", "description": "限定城市（可选），如 '西安'"},
                },
                "required": ["address"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_pois",
            "description": "高德 POI 搜索：按关键字（或指定坐标周边）搜索景点、博物馆、街区等地点，用于补充本地景点库之外的地点。返回名称、类别、地址、坐标。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如 '西安'"},
                    "keyword": {"type": "string", "description": "搜索关键字，如 '博物馆'、'夜市'"},
                    "types": {"type": "string", "description": "高德 POI 类型码（可选），如 '110000'"},
                    "limit": {"type": "integer", "description": "返回数量 1-20，默认 8"},
                    "location": {"type": "string", "description": "可选，'lng,lat'，给出则按周边搜索"},
                    "radius": {"type": "integer", "description": "周边搜索半径（米，可选）"},
                },
                "required": ["city", "keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "route",
            "description": "路径规划：计算两个坐标之间的 distance_m 距离（米）与 duration_min 耗时（分钟）。mode：walking（步行，约1.5km内）/ transit（公交地铁，默认）/ driving（驾车/打车）。相邻景点之间要调用它获取真实交通耗时。",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "起点坐标 'lng,lat'"},
                    "destination": {"type": "string", "description": "终点坐标 'lng,lat'"},
                    "mode": {"type": "string", "enum": ["walking", "transit", "driving"], "description": "出行方式，默认 transit"},
                    "city": {"type": "string", "description": "公交模式下起点城市（可选）"},
                    "cityd": {"type": "string", "description": "公交模式下终点城市（可选，跨城时填）"},
                },
                "required": ["origin", "destination", "mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询目的地城市在指定日期列表的天气实况与预报。返回 forecasts（按日期）、is_rainy（是否有雨雪）与 unavailable_dates（超出预报范围，约未来3-4天，此时 available=false，不得编造天气）。行程中每天都要参考它决定室内/室外与雨天备选。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如 '北京'"},
                    "dates": {"type": "array", "items": {"type": "string"}, "description": "日期列表 YYYY-MM-DD（行程每一天）"},
                },
                "required": ["city", "dates"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_attractions",
            "description": "查询本地景点库：返回该城市景点的权威信息（门票 ticket_price、开放时间 open_hours、建议时长 suggested_hours、室内外 indoor、片区 area、标签 tags、坐标 lng/lat、是否需预约 booking_required）。挑选景点必须来自它的返回结果或 search_pois 的结果。可按关键词/类别/最高票价/标签/室内外筛选。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名"},
                    "keyword": {"type": "string", "description": "关键词（可选），如 '博物馆'、'夜景'"},
                    "category": {"type": "string", "description": "类别（可选），如 博物馆 / 自然 / 人文 / 美食街区 / 主题乐园"},
                    "max_price": {"type": "number", "description": "最高门票（元，可选）"},
                    "tags": {"type": "array", "items": {"type": "string"}, "description": "必须含有的标签（可选）"},
                    "indoor": {"type": "string", "enum": ["室内", "室外", "半室外"], "description": "按室内外筛选（可选），雨天找 '室内'"},
                    "limit": {"type": "integer", "description": "返回数量，默认 15"},
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_budget",
            "description": "预算计算器：输入城市、天数、人数、单人门票合计等，由程序计算往返大交通、住宿、餐饮、市内交通、门票的明细、合计与是否超预算。禁止自己心算预算，提交行程前可用它检查。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "origin": {"type": "string", "description": "出发地城市（可选）"},
                    "days": {"type": "integer", "description": "行程天数"},
                    "party": {
                        "type": "object",
                        "properties": {
                            "adults": {"type": "integer"}, "children": {"type": "integer"}, "elderly": {"type": "integer"},
                        },
                    },
                    "tickets_per_person": {"type": "number", "description": "单人门票合计（元）= 各收费景点门票之和"},
                    "limit": {"type": "number", "description": "预算上限（元）"},
                    "transport_roundtrip": {"type": "number", "description": "往返大交通总价（仅当用户给出时填）"},
                    "hotel_per_night": {"type": "number", "description": "每间每晚住宿预算（可选）"},
                    "food_per_person_day": {"type": "number", "description": "每人每天餐饮预算（可选）"},
                    "local_transport_per_person_day": {"type": "number", "description": "每人每天市内交通预算（可选）"},
                },
                "required": ["city", "days"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_itinerary",
            "description": "提交最终行程（终止工具）。信息收集完毕、行程排好后必须调用本工具提交结构化行程 JSON；程序会校验预算、开放时间、每日时长、雨天规则、重复景点、景点来源等硬约束，不通过会退回让你修改重排。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "notes": {"type": "string", "description": "给用户的补充说明（可选）"},
                    "days_plan": {
                        "type": "array",
                        "description": "按天排列的行程",
                        "items": {
                            "type": "object",
                            "properties": {
                                "date": {"type": "string", "description": "YYYY-MM-DD"},
                                "weather": {"type": "string", "description": "当天天气概况（无预报则写 '未获取预报'）"},
                                "rain_plan": {"type": "string", "description": "雨天备选方案（每天都要写；雨天必须写明改去哪个室内景点）"},
                                "items": {
                                    "type": "array",
                                    "description": "当天安排，按时间顺序。至少包含上午/下午景点；用餐可用 slot='午餐'/'晚餐'",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "slot": {"type": "string", "description": "上午 / 午餐 / 下午 / 晚餐 / 晚上 / 全天"},
                                            "name": {"type": "string", "description": "景点或餐厅名称，必须是 find_attractions 或 search_pois 返回过的名字"},
                                            "start_time": {"type": "string", "description": "开始时间 HH:MM"},
                                            "duration_h": {"type": "number", "description": "停留时长（小时），景点取 suggested_hours"},
                                            "ticket": {"type": "number", "description": "门票单价（元/人）"},
                                            "indoor": {"type": "boolean", "description": "是否室内（室内=true）"},
                                            "transport": {
                                                "type": "object",
                                                "description": "从上一个地点到这里的交通",
                                                "properties": {
                                                    "mode": {"type": "string", "description": "步行/地铁/公交/打车/驾车/高铁"},
                                                    "from": {"type": "string", "description": "出发地点（如 '酒店' 或上一个景点名）"},
                                                    "minutes": {"type": "number", "description": "耗时（分钟）"},
                                                },
                                                "required": ["mode", "minutes"],
                                            },
                                            "note": {"type": "string", "description": "提示（如需预约、闭馆日、适合老人等）"},
                                        },
                                        "required": ["slot", "name", "duration_h"],
                                    },
                                },
                            },
                            "required": ["date", "items", "rain_plan"],
                        },
                    },
                },
                "required": ["days_plan"],
            },
        },
    },
]

TOOL_NAMES = [t["function"]["name"] for t in TOOL_SCHEMAS]

ARG_MODELS: dict[str, type[BaseModel]] = {
    "geocode": GeocodeArgs,
    "search_pois": SearchPoisArgs,
    "route": RouteArgs,
    "get_weather": GetWeatherArgs,
    "find_attractions": FindAttractionsArgs,
    "calc_budget": CalcBudgetArgs,
    "submit_itinerary": Itinerary,
}


def format_validation_error(e: ValidationError) -> str:
    msgs = []
    for err in e.errors()[:8]:
        loc = ".".join(str(x) for x in err.get("loc", ()))
        msgs.append(f"{loc}: {err.get('msg')}")
    return "；".join(msgs)


def validate_args(name: str, args: Any) -> tuple[Any, str | None]:
    """校验工具参数。返回 (parsed_model, error_str|None)。"""
    model = ARG_MODELS.get(name)
    if model is None:
        return None, f"未知工具：{name}"
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None, "参数必须是 JSON 对象"
    try:
        return model.model_validate(args), None
    except ValidationError as e:
        return None, format_validation_error(e)
