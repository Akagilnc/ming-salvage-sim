"""Writable entity fields: one authority for model input and numeric landing."""

import json
from dataclasses import dataclass
from typing import Any, Literal, Never

from pydantic_ai import ModelRetry

from ming.middle.declaration import Fact


@dataclass(frozen=True)
class FieldRule:
    meaning: str
    unit: str = "无单位"
    mode: Literal["value", "delta"] = "value"
    bounds: tuple[float, float] | None = None
    numeric: bool = False


RIGID_STIPENDS = frozenset(("官俸_base", "宗室禄米_base", "内廷俸_base", "妃嫔_base"))
RIGID_RATES = frozenset(k.removesuffix("_base") + "_rate" for k in RIGID_STIPENDS)
RIGID_ITEMS = RIGID_STIPENDS | RIGID_RATES

DISTRIBUTION = "事务的银按原案分笔，只有本次实际散到收方手里的银两才算给散；收方可以是军队、财政科目，也可以是地区、属地、阶级等账本已有实体，赈银即散给受赈的那一处或那一阶级。补饷须实散兵丁才抵旧欠。起解在途、抵达验收、事后追验旧凭据只记进展，不把累计数当作本次给散。"


# No inferred fields from save data: catalogue edits and new entities use this
# same table. Unbounded state fields retain the existing pass-through behavior.
FIELDS: dict[tuple[str, str], FieldRule] = {
    ("account", "taels"): FieldRule("负数为向 counterpart 实拨的款，余额封顶；正数为抄没、捐输等无出处进项。库间借还见 purpose。", "两", "delta", numeric=True),
    ("account", "forgiven_taels"): FieldRule("本库欠 counterpart 获豁免的银数，冲减 debt_taels（按债权库列的欠银），现银不变。", "两", "delta", numeric=True),
    ("account", "payment_order"): FieldRule("完整列一次各项：军饷和财政项用原名，专款用 EntityRef（affair，正名），同名分列。军饷含京运补（改额用 region.jingyun_grant）。军饷、专款按序，国库相邻常支不足同比折支。新增专款默认追加，同份改序须列入。"),
    ("account", "army_order"): FieldRule("交完整可付军队正名列表，每军一次；军饷按第一军起先付，余额不足后军记欠。"),
    ("affair", "taels"): FieldRule(DISTRIBUTION + "按 facts、changes 顺序给散，后款不垫前支。同份先建案，再由 account.taels 起解，最后原案分笔交负数、counterpart、purpose，按余银封顶，不再扣库。text 写收方与散法，改解直接给新收方，不转另一案。", "两", "delta", numeric=True),
    ("affair", "text"): FieldRule("事务来龙去脉的原文。"),
    ("affair", "theater"): FieldRule("本事所属战区。跨区一事按因果脉络明示。"),
    ("affair", "region"): FieldRule("本事主地区正名。无主地区不填。"),
    ("affair", "status"): FieldRule("事务现状，取值见 AffairStatus。照实况记：底下的事都已平息即往事，不凭宣布了结；又起波澜记回在办。新立事务不必交，未记往事即在办。"),
    ("affair", "monthly_funding"): FieldRule("见 MonthlyFunding，落账当月即付首笔，此后按月；勿重复交 taels。停拨或到期再拨同此，改 amount 调额，零停拨。"),
    ("affair", "payment_policy"): FieldRule("付款政策，见 PaymentPolicy；不代替专款止期，欠额与当月已付由引擎写。"),
    ("army", "payment_policy"): FieldRule("军饷付款政策，见 PaymentPolicy；欠饷与当月已付由引擎写。"),
    ("fiscal", "payment_policy"): FieldRule(
        "见 PaymentPolicy。官俸、宗室禄米（全国各省）、内廷俸、妃嫔只准 defer 记欠，不改额率。"
        "建筑维护_base 是建筑月度修缮养护用度。"
    ),
    ("fiscal", "value"): FieldRule("账本所列财政科目调整后的数值。", "_base：万两/月；_rate：百分数（3.5 表示 3.5%）", numeric=True),
    ("historical_event", "terminal_state"): FieldRule("本局已定的终态，取值见 EventState。"),
    ("historical_event", "terminal_reason"): FieldRule("历史事件的结局或缘由（非空文字）。"),
    ("incumbency", "holders"): FieldRule("正任变更后的完整人名名单；一员最多一人，免全体写空名单。任免规则见 APPOINTMENT_RULES。"),
    ("incumbency", "acting"): FieldRule("暂署完整人名名单；按戏文声明撤署时写空名单，含义见暂署。"),
    ("incumbency", "multiple"): FieldRule("仅改单地外官员额用此项，entity 写属地加官名；true 多员、false 一员。优先于官名通则，空缺也可单定，不改名单。"),
    ("world", "imperial_prestige"): FieldRule("皇威。", "量表点", "value", (0, 100), True),
    ("world", "game_over"): FieldRule("崇祯本人失去皇位、性命或临朝听政之权即写入，不论朝廷是否延续（见 GameOver），一经落账本局结束。"),
    ("world", "era"): FieldRule("现行年号（见 Era）。改元之旨生效、新年号开始纪年时写入，诏定来年改元的到来年正月写；未改元则旧号续用。"),
    ("world", "public_support"): FieldRule("天下民心。", "量表点", "value", (0, 100), True),
    ("faction", "satisfaction"): FieldRule("派系满意度。", "量表点", "value", (0, 100), True),
    ("class", "satisfaction"): FieldRule("地区阶级满意度。", "量表点", "value", (0, 100), True),
    ("region", "public_support"): FieldRule("省份民心。", "量表点", "value", (0, 100), True),
    ("power", "satisfaction"): FieldRule("势力满意度。", "量表点", "value", (0, 100), True),
    ("army", "manpower"): FieldRule("在册额兵数（月饷按此核算）。", "人", numeric=True),
    ("army", "actual_manpower"): FieldRule("实有可战兵数（不含空额）；军饷按 manpower 额兵发，战力按实兵判；清核空额核减 manpower 可省月饷。", "人", numeric=True),
    ("army", "salary_rate"): FieldRule("每兵月饷。明军月应付万两=manpower×饷率÷10000，再应用付款政策。", "两/人/月", numeric=True),
    ("army", "firearm_equipment"): FieldRule("火器饱和度，鸟铳、三眼铳、佛郎机归此轴。", "量表点", bounds=(0, 100), numeric=True),
    ("army", "cannon_equipment"): FieldRule("随军红夷级重炮，不含城防炮。", "门", bounds=(0, 12), numeric=True),
    ("building", "maintenance"): FieldRule("单栋建筑月维护费，零为不计费。月结汇总为建筑维护_base 的应付基数；停修或核减官署修缮见 fiscal.payment_policy。", "万两/月", numeric=True),
    ("building", "condition"): FieldRule("建筑状况；月产乘以此值/100。", "百分数", numeric=True),
    ("building", "output_amount"): FieldRule("建筑每月满状况产出，实际乘以 condition/100。", "随 output_metric：银两为万两/月，皇威/民心为点/月", numeric=True),
    ("building", "output_metric"): FieldRule("产出计入国库、内库、皇威、民心或空字符串（无产出）。"),
    ("region", "jingyun_grant"): FieldRule("奉旨调整本省京运补月额，交扣除沿途损耗前的新定额，零为停拨。", "万两/月", numeric=True),
    ("region", "fiscal_surcharge"): FieldRule("三饷以外的本省加派月额。", "万两/月", numeric=True),
    ("region", "arrears_rate"): FieldRule("省逋赋率，灾荒兵变抬高，清丈招抚压低。", "比例", "value", (0, 1), True),
    ("region", "remittance_retention"): FieldRule("奏留或截留起运比例，默认0，留本省库。", "比例", "value", (0, 1), True),
    ("region", "embezzlement_rate"): FieldRule("京运补中饱率，贪墨抬高，查办压低。", "比例", "value", (0, 1), True),
    ("region", "transit_loss_rate"): FieldRule("起运漂没率，路阻抬高，整顿压低。", "比例", "value", (0, 1), True),
    ("person", "taels"): FieldRule("抄没、追赃、输捐只在本人交负数，单位两（万两乘一万），家产封顶。须填 counterpart，入太仓用 entity_type=account、entity=国库，入内帑用内库，专充边饷可直付 army（purpose 补欠或当月饷）或专款 affair。向皇帝只报家产约数。", "两", "delta", numeric=True),
    ("person", "location"): FieldRule("启程目的地，必填 departure_day。用 territory 正名或别名，尽量到府县如蓟州遵化县，无属地用 region 正名如朝鲜。京城写京师（方可宣入殿），京外不详写北直隶。引擎按里程和行速定到达日，届时改所在地，途中不可改道。"),
    ("person", "departure_day"): FieldRule("本月实际启程日，交整数，不受旨意送达日约束。", "日", bounds=(1, 30), numeric=True),
    ("person", "travel_speed"): FieldRule("启程行速：常速（默认）、加急、押运。里程除以日速向上取整。", "档"),
    ("person", "name"): FieldRule("人物姓名；账本实体键不随字段更名。"),
    ("person", "aliases"): FieldRule("人物别名列表。"),
    ("person", "ability"): FieldRule("人物能力。", "量表点，原样记新值"),
    ("person", "birth_year"): FieldRule("出生年份。", "公元年"),
    ("person", "courage"): FieldRule("胆识。", "量表点，原样记新值"),
    ("person", "debut_year"): FieldRule("登场年份。", "公元年"),
    ("person", "debut_month"): FieldRule("登场月份。", "月"),
    ("person", "debut_office"): FieldRule("史实登场官职文字，不是现任记录。"),
    ("person", "faction"): FieldRule("所属派系。"),
    ("person", "historical_death_year"): FieldRule("史实去世年份参考，不是游戏死亡状态。", "公元年"),
    ("person", "historical_death_month"): FieldRule("史实去世月份参考。", "月"),
    ("person", "historical_office"): FieldRule("史实官职参考文字，不是现任记录。"),
    ("person", "identity"): FieldRule("人物对所属派系的认同度。", "量表点，原样记新值"),
    ("person", "identity_description"): FieldRule("人物处境；罢去全部官职时写罢官原因，在任时显示任职记录而非此文。"),
    ("person", "integrity"): FieldRule("操守。", "量表点，原样记新值"),
    ("person", "intrigue"): FieldRule("权谋。", "量表点，原样记新值"),
    ("person", "loyalty"): FieldRule("对皇帝的忠心。", "量表点，原样记新值"),
    ("person", "personal_skills"): FieldRule("个人技能资料。"),
    ("person", "power_id"): FieldRule("所属势力的账本正名。"),
    ("person", "rank"): FieldRule("品秩资料，不代替任职记录。"),
    ("person", "reason_code"): FieldRule("人物当前处境原因代码，原样记录。"),
    ("person", "seed_guilt"): FieldRule("开局罪责与把柄资料。"),
    ("person", "source"): FieldRule("人物资料出处。"),
    ("person", "status"): FieldRule("人物当前状态；active 为活动状态。新写的非 active 状态用中文写处境，如下狱、身故；不等于任职。已有所在地的人，本份声明非 active 时引擎终止行程、清候见；无所在地时只记状态。"),
    ("person", "status_reason"): FieldRule("人物状态缘由文字。"),
    ("person", "style"): FieldRule("人物行事说话风格。"),
    ("person", "summary"): FieldRule("人物概况。"),
    ("army", "id"): FieldRule("军队标识资料，不改实体键。"),
    ("army", "name"): FieldRule("军队名称资料，不改实体键。"),
    ("army", "commander"): FieldRule("军队统帅姓名。"),
    ("army", "controller"): FieldRule("实际控制者文字。"),
    ("army", "equipment"): FieldRule("一般装备状况。", "量表点，原样记新值"),
    ("army", "loyalty"): FieldRule("军队忠诚。", "量表点，原样记新值"),
    ("army", "mobility"): FieldRule("机动能力。", "量表点，原样记新值"),
    ("army", "morale"): FieldRule("军队士气。", "量表点，原样记新值"),
    ("army", "owner_power"): FieldRule("所属势力账本正名。"),
    ("army", "station"): FieldRule("驻地文字。"),
    ("army", "station_region"): FieldRule("驻扎地区账本正名。"),
    ("army", "status"): FieldRule("军队状态。"),
    ("army", "supply"): FieldRule("军队补给情况。", "量表点，原样记新值"),
    ("army", "theater"): FieldRule("所在战区文字。"),
    ("army", "training"): FieldRule("训练程度。", "量表点，原样记新值"),
    ("army", "troop_type"): FieldRule("兵种文字。"),
    ("building", "category"): FieldRule("建筑类别。"),
    ("building", "id"): FieldRule("建筑标识资料，不改实体键。"),
    ("building", "level"): FieldRule("建筑等级。", "级，原样记新值"),
    ("building", "name"): FieldRule("建筑名称资料，不改实体键。"),
    ("building", "region_id"): FieldRule("所在地区账本正名。"),
    ("building", "risk"): FieldRule("贪腐、事故、被毁风险。", "量表点，原样记新值"),
    ("building", "status"): FieldRule("建筑状态。"),
    ("class", "agenda"): FieldRule("阶级诉求。"),
    ("class", "leverage"): FieldRule("阶级可用筹码。"),
    ("class", "name"): FieldRule("阶级名称资料，不改实体键。"),
    ("class", "population"): FieldRule("该阶级人口。", "人"),
    ("class", "region_id"): FieldRule("所在地区账本正名。"),
    ("faction", "agenda"): FieldRule("派系诉求。"),
    ("faction", "leverage"): FieldRule("派系可用筹码。"),
    ("faction", "name"): FieldRule("派系名称资料，不改实体键。"),
    ("power", "agenda"): FieldRule("势力诉求。"),
    ("power", "aliases"): FieldRule("势力别名列表。"),
    ("power", "cohesion"): FieldRule("势力凝聚力。", "量表点，原样记新值"),
    ("power", "id"): FieldRule("势力标识资料，不改实体键。"),
    ("power", "kind"): FieldRule("势力类别。"),
    ("power", "last_action"): FieldRule("势力最近行动文字。"),
    ("power", "leader"): FieldRule("势力领袖文字。"),
    ("power", "leverage"): FieldRule("势力可用筹码。"),
    ("power", "military_strength"): FieldRule("势力军力。", "量表点，原样记新值"),
    ("power", "name"): FieldRule("势力名称资料，不改实体键。"),
    ("power", "stance"): FieldRule("势力立场。"),
    ("power", "status"): FieldRule("势力状态。"),
    ("power", "supply"): FieldRule("势力补给情况。", "量表点，原样记新值"),
    ("region", "controlled_by"): FieldRule("控制本地区的势力账本正名。"),
    ("region", "gentry_resistance"): FieldRule("士绅阻力。", "量表点，原样记新值"),
    ("region", "grain_security"): FieldRule("地区总粮储。", "万石"),
    ("region", "fund_transfer"): FieldRule("见 RegionTransfer，调拨本省省库、火耗或中饱银至省库、国库或军队，按余额封顶。"),
    ("region", "hidden_land"): FieldRule("交清丈后尚隐万亩数，引擎同步反向调整 registered_land 守恒，按累计升科增赋。", "万亩", "value", (0, 30000), True),
    ("region", "human_disaster"): FieldRule("人祸状况文字。"),
    ("region", "id"): FieldRule("地区标识资料，不改实体键。"),
    ("region", "kind"): FieldRule("地区类别。"),
    ("region", "military_pressure"): FieldRule("军事压力。", "量表点，原样记新值"),
    ("region", "name"): FieldRule("地区名称资料，不改实体键。"),
    ("region", "natural_disaster"): FieldRule("天灾状况文字。"),
    ("region", "on_restore"): FieldRule("恢复控制时的设定资料，原样存储。"),
    ("region", "population"): FieldRule("地区人口。", "人"),
    ("region", "registered_land"): FieldRule("在册田亩只随 hidden_land 变动。", "万亩"),
    ("region", "status"): FieldRule("地区状态。"),
    ("region", "tax_per_turn"): FieldRule("地区旧税额资料；实际财政由月结 fiscal 核算。", "万两/月"),
    ("region", "unrest"): FieldRule("动乱程度。", "量表点，原样记新值"),
    ("world", "name"): FieldRule("天下名称资料，不改实体键。"),
    ("dossier", "burden"): FieldRule("人物所负责任与牵累材料。"),
    ("dossier", "episode"): FieldRule("人物经历材料。"),
    ("dossier", "identity"): FieldRule("人物身份材料。"),
    ("dossier", "motivation"): FieldRule("人物动机材料。"),
    ("dossier", "temperament"): FieldRule("人物性情材料。"),
    ("office", "aliases"): FieldRule("官职别名列表。"),
    ("office", "department"): FieldRule("所属衙门。"),
    ("office", "external"): FieldRule("是否外官、须带属地。"),
    ("office", "multiple"): FieldRule("官名通则，true 多员、false 一员。用于京官；外官仅明令全国一律时用，覆盖该官各地旧例（含空缺）。单改一地用 incumbency.multiple。"),
    ("office", "name"): FieldRule("官职名称资料，不改实体键。"),
    ("office", "source"): FieldRule("官职史料出处。"),
    ("territory", "aliases"): FieldRule("属地别名列表。"),
    ("territory", "level"): FieldRule("属地行政层级。"),
    ("territory", "name"): FieldRule("属地名称资料，不改实体键。"),
    ("territory", "region"): FieldRule("所属账本地区。"),
    ("territory", "source"): FieldRule("属地史料出处。"),
    ("relationship", "context"): FieldRule("关系事件前情。"),
    ("relationship", "event_kind"): FieldRule("关系事件类别。"),
    ("relationship", "evidence"): FieldRule("关系事件史料依据。"),
    ("relationship", "origin"): FieldRule("关系事件来源标识。"),
    ("relationship", "period"): FieldRule("关系事件时期文字。"),
    ("relationship", "source"): FieldRule("关系发起方。"),
    ("relationship", "target"): FieldRule("关系所向方。"),
    ("relationship", "year"): FieldRule("关系事件年份。", "公元年"),
    ("relationship_summary", "founding_lines"): FieldRule("关系底色材料列表。"),
    ("relationship_summary", "source"): FieldRule("关系发起方。"),
    ("relationship_summary", "target"): FieldRule("关系所向方。"),
}

FIELDS_BY_KIND: dict[str, dict[str, FieldRule]] = {}
for (kind, field), rule in FIELDS.items():
    FIELDS_BY_KIND.setdefault(kind, {})[field] = rule
FIELDS_BY_KIND["distance"] = {}  # Read-only mileage table.


def fail(field: str, value: object, expected: object, how: str) -> Never:
    raise ModelRetry(json.dumps({
        "field": field, "current": value, "expected": expected, "action": how,
    }, ensure_ascii=False))


def check_rigid_value(fact: Fact, field: str, value: Any) -> None:
    if field == "value" and fact.entity_type == "fiscal" and fact.entity in RIGID_ITEMS:
        fail("fiscal.value", value, "刚性俸禄定额和比率不可改", "改用对应 _base 的 payment_policy.defer。")


def field_values(
    fact: Fact,
    data: dict[str, Any],
    amount: float | None,
) -> dict[str, Any]:
    nominal = {c.field: c.value for c in fact.changes}
    if "terminal_state" in nominal and "terminal_state" in data:
        fail("historical_event.terminal_state", nominal["terminal_state"], data["terminal_state"], "此事已有终态，删去重复的终态声明。")
    if fact.entity_type == "fiscal" and fact.entity == "建筑维护_base" and "value" in nominal:
        fail("fiscal.value", nominal["value"], "建筑维护_base 按各建筑维护费汇总", "改用 payment_policy。")
    if "value" in nominal:
        check_rigid_value(fact, "value", nominal["value"])
    actual = dict(nominal)
    if amount is not None:
        actual["taels"] = amount
    for field, value in actual.items():
        rule = FIELDS[fact.entity_type, field]
        if rule.bounds is not None:
            value = min(rule.bounds[1], max(rule.bounds[0], value))
        actual[field] = value
    if "payment_policy" in actual:
        actual["payment_policy"] = {key: min(1, max(0, value)) if key in {"factor", "defer"} else value
                                    for key, value in actual["payment_policy"].items()}
        if fact.entity_type == "fiscal" and fact.entity in RIGID_STIPENDS and actual["payment_policy"].get("factor", 1) < 1:
            fail("fiscal.payment_policy", actual["payment_policy"], "刚性俸禄不可削额免债，减发改用 defer（少发记欠）", "将 factor 改为 1，按需设 defer。")
    changes = dict(actual)
    if fact.entity_type == "region":
        region_changes(data, actual, changes)
    if amount is not None:
        if fact.entity_type in ("account", "person"):
            changes["taels"] += data.get("taels", 0)
        else:
            del changes["taels"]
    return {"text": fact.text, "changes": changes, "nominal": nominal, "actual": actual, "audience": fact.audience}


def region_changes(data: dict[str, Any], actual: dict[str, Any], changes: dict[str, Any]) -> None:
    if "hidden_land" in changes:
        total = float(data.get("registered_land", 0)) + float(data.get("hidden_land", 0))
        hidden = min(total, max(0.0, float(changes["hidden_land"])))
        changes["hidden_land"] = actual["hidden_land"] = hidden
        changes["registered_land"] = total - hidden
        if "registered_land" in actual:
            actual["registered_land"] = changes["registered_land"]
    elif "registered_land" in changes:
        fail("region.registered_land", changes["registered_land"], "田亩守恒，只经 hidden_land 清丈升科变动", "改交清丈后尚隐万亩数 hidden_land。")
    if "jingyun_grant" in changes:
        fiscal = data.get("fiscal", {})
        if "settle" not in fiscal or actual["jingyun_grant"] < 0:
            fail("region.jingyun_grant", actual["jingyun_grant"], "有省库的地区，月额非负",
                 "核对省份与京运补月额后重交整份。")
        settle = fiscal["settle"]
        params = {**settle["p"], "拨付gross": changes.pop("jingyun_grant")}
        changes["fiscal"] = {**fiscal, "settle": {**settle, "p": params}}
