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


DISTRIBUTION = "事务的银按原案分笔，只有本次实际散到收方手里的银两才算给散；收方可以是军队、财政科目，也可以是地区、属地、阶级等账本已有实体，赈银即散给受赈的那一处或那一阶级。补饷须实散兵丁才抵旧欠。起解在途、抵达验收、事后追验旧凭据只记进展，不把累计数当作本次给散。"


# No inferred fields from save data: catalogue edits and new entities use this
# same table. Unbounded state fields retain the existing pass-through behavior.
FIELDS: dict[tuple[str, str], FieldRule] = {
    ("account", "taels"): FieldRule("账户银两；交带正负号的增减，不交余额。有出处的款只在付方声明负数及 counterpart；按出处实有封顶，收方由引擎同数记账。正数且不带 counterpart 只限抄没、捐输等没有出处存量的一次性进项；例行税银等月收支由引擎核算，不申报。", "两", "delta", numeric=True),
    ("account", "payment_order"): FieldRule("交完整付款项目列表，每项一次；京运补随军饷拨付，不单列，奉旨调省额改该省 region.jingyun_grant；军饷与事务按月专款仍按序先付。国库相邻的财政常支若余额不足，按可付额同比例折支。军饷与财政科目沿用账本字符串，事务用 EntityRef {entity_type: 'affair', entity: 正名}，同名不同类互不替代；本份未排定的新立按月专款由引擎追加到出款库末尾；同份改序须列入新专款，引擎保留显式所排位置。"),
    ("account", "army_order"): FieldRule("交完整可付军队正名列表，每军一次；军饷按第一军起先付，余额不足后军记欠。"),
    ("affair", "taels"): FieldRule(DISTRIBUTION + "现金按 facts 及其 changes 的声明次序逐笔核算，后款不垫前支。同份新案先单列 affair 建案（create=true），再列 account.taels 起解入案，最后另列原案给散（create=false），多笔按实际给散先后列。给散时在原事务按给散额交负数，counterpart 指向实际收方，purpose 按该栏说明；每笔以原款余银封顶，不再扣库。散给谁、怎么散写在本条 text。事务的银不转给另一桩事务，改解由原事务直接散给新收方。", "两", "delta", numeric=True),
    ("affair", "text"): FieldRule("事务来龙去脉的原文。"),
    ("affair", "theater"): FieldRule("本事所属战区。跨区一事按因果脉络明示。"),
    ("affair", "region"): FieldRule("本事主地区正名。无主地区不填。"),
    ("affair", "status"): FieldRule("事务现状，取值见 AffairStatus。照实况记：底下的事都已平息即往事，不凭宣布了结；又起波澜记回在办。新立事务不必交，未记往事即在办。"),
    ("affair", "monthly_funding"): FieldRule("按月专款，形状与含义见 MonthlyFunding；头一笔在声明落账当月（账上此刻的月份）由引擎付，此后每月一笔，头一笔不再另记一次性 taels；停拨或到期后再拨同此；改 amount 减额，零为停拨。"),
    ("affair", "payment_policy"): FieldRule("付款政策，见 PaymentPolicy；不代替专款止期，欠额与当月已付由引擎写。"),
    ("army", "payment_policy"): FieldRule("军饷付款政策，见 PaymentPolicy；欠饷与当月已付由引擎写。"),
    ("fiscal", "payment_policy"): FieldRule(
        '财政科目付款政策，见 PaymentPolicy；欠额与当月已付由引擎写。停修或核减官署修缮（月约32万两），'
        '直接改 ("fiscal", "建筑维护_base") 的 payment_policy：{"defer": 0.5} 实付减半，'
        '{"defer": 1} 全额暂缓，缓付记欠。勿误扣工部日常工程_base（5万两/月）。'
    ),
    ("fiscal", "value"): FieldRule("财政科目的新值，不累加；具体科目按账本目录。", "_base：万两/月；_rate：百分数（3.5 表示 3.5%）", numeric=True),
    ("historical_event", "terminal_reason"): FieldRule("历史事件结局，只取该事件 terminal_reason_labels；留中的办理见留中。"),
    ("incumbency", "holders"): FieldRule("正任变更后的完整人名名单；一员最多一人，免全体写空名单。任免规则见 APPOINTMENT_RULES。"),
    ("incumbency", "acting"): FieldRule("暂署完整人名名单；按戏文声明撤署时写空名单，含义见暂署。"),
    ("incumbency", "multiple"): FieldRule("仅改单地外官员额用此项，entity 写属地加官名；true 多员、false 一员。优先于官名通则，空缺也可单定，不改名单。"),
    ("world", "imperial_prestige"): FieldRule("皇威；交 0–100 新值，不交增减。", "量表点", "value", (0, 100), True),
    ("world", "game_over"): FieldRule("国祚倾覆终局（见 GameOver）；京师核心防线已破且未出逃迁都、也未挽回时立即写入，其余危局须先告警仍无力挽回才写，一经落账本局结束。"),
    ("world", "public_support"): FieldRule("天下民心；交 0–100 新值，不交增减。", "量表点", "value", (0, 100), True),
    ("faction", "satisfaction"): FieldRule("派系满意度；交 0–100 新值，不交增减。", "量表点", "value", (0, 100), True),
    ("class", "satisfaction"): FieldRule("地区阶级满意度；交 0–100 新值，不交增减。", "量表点", "value", (0, 100), True),
    ("region", "public_support"): FieldRule("省份民心；交 0–100 新值，不交增减。", "量表点", "value", (0, 100), True),
    ("power", "satisfaction"): FieldRule("势力满意度；交 0–100 新值，不交增减。", "量表点", "value", (0, 100), True),
    ("army", "manpower"): FieldRule("在册额兵数（月饷按此核算）。", "人", numeric=True),
    ("army", "actual_manpower"): FieldRule("实有可战兵数（不含空额）；军饷按 manpower 额兵发，战力按实兵判；清核空额核减 manpower 可省月饷。", "人", numeric=True),
    ("army", "salary_rate"): FieldRule("每兵月饷，不是整军总额；大明所属且有饷率的军队，整军月基准应付为兵数×饷率÷10000 万两，再应用付款政策。", "两/人/月", numeric=True),
    ("army", "firearm_equipment"): FieldRule("火器饱和度，鸟铳、三眼铳、佛郎机归此轴。", "量表点", bounds=(0, 100), numeric=True),
    ("army", "cannon_equipment"): FieldRule("随军红夷级重炮，不含城防炮。", "门", bounds=(0, 12), numeric=True),
    ("building", "maintenance"): FieldRule("单栋建筑月维护费，零为不计费。月结汇总为建筑维护_base 的应付基数；停修或核减官署修缮见 fiscal.payment_policy。", "万两/月", numeric=True),
    ("building", "condition"): FieldRule("建筑状况；月产乘以此值/100。", "百分数", numeric=True),
    ("building", "output_amount"): FieldRule("建筑每月满状况产出，实际乘以 condition/100。", "随 output_metric：银两为万两/月，皇威/民心为点/月", numeric=True),
    ("building", "output_metric"): FieldRule("产出计入国库、内库、皇威、民心或空字符串（无产出）。"),
    ("region", "jingyun_grant"): FieldRule("奉旨调整本省京运补月额，交扣除沿途损耗前的新定额，零为停拨。", "万两/月", numeric=True),
    ("region", "fiscal_surcharge"): FieldRule("省加派月额目标值，不逐月累加，不写进三饷应征。", "万两/月", numeric=True),
    ("region", "arrears_rate"): FieldRule("省逋赋率（0–1 新值，不交增减），覆盖开局基线；灾荒兵变抬高、清丈招抚压低。", "比例", "value", (0, 1), True),
    ("region", "remittance_retention"): FieldRule("省起运奏留/截留比例（0–1 新值，不交增减），默认 0；准奏留或截留起运时抬高，相应份额改入本省省库。", "比例", "value", (0, 1), True),
    ("region", "embezzlement_rate"): FieldRule("省拨付中饱率（0–1 新值，不交增减），覆盖开局基线；贪墨横行抬高、查办整饬压低。", "比例", "value", (0, 1), True),
    ("region", "transit_loss_rate"): FieldRule("省起运漂没率（0–1 新值，不交增减），覆盖开局基线；战乱路阻抬高、整顿漕运压低。", "比例", "value", (0, 1), True),
    ("person", "taels"): FieldRule("抄没、追赃、输捐只在本人记负数，按实有家产封顶。counterpart 通常为国库或内库；明旨专充边饷时可直付指定 army（purpose 依旨填补欠或当月饷）或解入专款 affair，不另记入库。向皇帝只报家产约数。", "两", "delta", numeric=True),
    ("person", "location"): FieldRule("人物启程声明的目的地；同时必填 departure_day。写属地（territory）正名或别名，能写到府州县就写到府州县，如蓟州遵化县；没有属地的地区写地区（region）正名，如朝鲜。京城写京师，只有在京师才算在京、能宣入殿；京外不详何处写北直隶。引擎按两地所属大地区的里程及 travel_speed 在启程落账时算定预计到达日，到期才改所在，在途不改道。"),
    ("person", "departure_day"): FieldRule("本月启程的日，按实际动身的日子声明；交整数，引擎夹到1–30，与当前年月合成 departure_date；不受旨意送达日约束。", "日", bounds=(1, 30), numeric=True),
    ("person", "travel_speed"): FieldRule("启程的行速档：常速、加急、押运；省略为常速。仅在启程时采用，不更改已在途行程；里程除以日行速度得天数，不满一日向上取整记到达日期。", "档"),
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
    ("region", "hidden_land"): FieldRule("交清丈后尚隐的万亩数。各省多有数百万亩隐田，通省清丈可查出数十至数百万亩，按实际进度升科。例：原隐 980 万亩，升科 100 万亩，交 880。引擎按累计升科面积增赋，按本省起运占比解太仓。", "万亩", "value", (0, 2000), True),
    ("region", "human_disaster"): FieldRule("人祸状况文字。"),
    ("region", "id"): FieldRule("地区标识资料，不改实体键。"),
    ("region", "kind"): FieldRule("地区类别。"),
    ("region", "military_pressure"): FieldRule("军事压力。", "量表点，原样记新值"),
    ("region", "name"): FieldRule("地区名称资料，不改实体键。"),
    ("region", "natural_disaster"): FieldRule("天灾状况文字。"),
    ("region", "on_restore"): FieldRule("恢复控制时的设定资料，原样存储。"),
    ("region", "population"): FieldRule("地区人口。", "人"),
    ("region", "registered_land"): FieldRule("在册田亩面积。", "万亩"),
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


def field_values(
    fact: Fact,
    data: dict[str, Any],
    amount: float | None,
) -> dict[str, Any]:
    nominal = {c.field: c.value for c in fact.changes}
    if fact.entity_type == "fiscal" and fact.entity == "建筑维护_base" and "value" in nominal:
        fail("fiscal.value", nominal["value"], "建筑维护_base 按各建筑维护费汇总", "改用 payment_policy。")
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
    changes = dict(actual)
    if "jingyun_grant" in changes:
        fiscal = data.get("fiscal", {})
        if "settle" not in fiscal or actual["jingyun_grant"] < 0:
            fail("region.jingyun_grant", [fact.entity, actual["jingyun_grant"]], "有省库的地区，月额非负",
                 "核对省份与京运补月额后重交整份。")
        settle = fiscal["settle"]
        params = {**settle["p"], "拨付gross": changes.pop("jingyun_grant")}
        changes["fiscal"] = {**fiscal, "settle": {**settle, "p": params}}
    if amount is not None:
        if fact.entity_type in ("account", "person"):
            changes["taels"] += data.get("taels", 0)
        else:
            del changes["taels"]
    return {"text": fact.text, "changes": changes, "nominal": nominal, "actual": actual, "audience": fact.audience}
