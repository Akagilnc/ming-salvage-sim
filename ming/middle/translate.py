"""One retry owner for declarations. Exhaustion alone becomes an unhandled fact."""

import json
from collections.abc import Sequence
from typing import Any, cast

from sqlalchemy import JSON, func, true, type_coerce
from pydantic_ai.models import Model
from pydantic_ai import (
    Agent,
    PromptedOutput,
    RunContext,
    capture_run_messages,
)
from pydantic_ai.exceptions import ToolRetryError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, RetryFeedbackPart

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Item, Ledger
from ming.middle.fiscal import levers, payable_army, settling
from ming.middle.declaration import (
    FIELD_SCHEMAS,
    Declaration,
    NightDeclaration,
    Unhandled,
    changed_entities,
)
from ming.middle.opening import REFERENCES
from ming.middle.appointments import (
    APPOINTMENT_ROLES, incumbency_record, office_feedback, office_pairs, office_resolution,
)
from ming.middle.rules import (
    MEMBER_ACTION, REFERENCE_ACTION, check_changes, check_rules, fail, name_expected, reference_key,
    require_location, require_reference,
)
from ming.middle.dispatch import (
    SEAT_CAPACITY, SEAT_INTENT, SEAT_TERRITORY, Translation, check_decree_links, funding_recipient, prepare,
)
from ming.middle.records import TranslationMaterials, read_records
from ming.middle.invoke import invoke
from ming.middle.fields import FIELDS_BY_KIND

APPOINTMENT_RULES = f"""任免只声明 incumbency：entity 用史书官名（京官如户部右侍郎、南京户部尚书；外官如陕西巡抚、保定府新城县知县），create=false。官职、属地由目录正名或别名精确解析，同名属地须带上级全名。holders、acting 和改制对象（incumbency.multiple 或 office.multiple）按字段表填写。首次任职或单地定额由引擎创建在任记录；人物不存 office、office_region、office_type 等任职字段。
普通官职改制和任免按 facts 顺序生效，改制本身不罢免、不迁任。{SEAT_TERRITORY}{SEAT_CAPACITY}{SEAT_INTENT}
升转新实职即离原任；旨里写明兼领、仍管或以原官出任的才保留旧职。没有这类写明时，在同份声明里从原任 holders 去掉此人；旧职本来无在任记录不必声明。新官替换同官同地原任，不动同官别地。任免不改变人物状态、所在、在场或行程。罢去全部官职时，在同份声明中把罢官原因写进此人的 identity_description 作为处境。
尚书现任只算掌部的一员；阁臣的尚书兼衔只记身份与履历文字，不写入在任记录。内阁首辅为单员职务，须为在任阁臣；同份声明可先任大学士再任首辅。离开全部阁职时同时卸首辅，新首辅只替原首辅这一职、不免其大学士。次辅只记身份。"""

_RULE_FIELDS = {
    ("world", "game_over"), ("region", "controlled_by"), ("army", "owner_power"),
    ("person", "location"), ("person", "travel_speed"), ("person", "status"),
    ("person", "identity_description"), ("army", "payment_policy"),
    ("building", "output_metric"), ("office", "multiple"),
}
_RULE_KINDS = frozenset(("account", "affair", "fiscal", "historical_event", "incumbency"))


def _strip_titles(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: _strip_titles(v)
            for k, v in cast(dict[str, Any], node).items()
            if not (k == "title" and isinstance(v, str))
        }
    if isinstance(node, list):
        return [_strip_titles(item) for item in cast(list[Any], node)]
    return node


def _compact_fields() -> Item:
    schemas = {schema.__name__: _strip_titles(schema.model_json_schema())
               for schema in dict.fromkeys(FIELD_SCHEMAS.values())}
    allowed: dict[str, Any] = {}
    for kind, rules in FIELDS_BY_KIND.items():
        if kind == "distance":
            allowed[kind] = "只读里程表，勿改"
            continue
        detailed: dict[str, Any] = {}
        plain: list[str] = []
        for field, rule in rules.items():
            is_ruled = (
                rule.mode != "value" or rule.bounds is not None or rule.numeric
                or kind in _RULE_KINDS or (kind, field) in _RULE_FIELDS
            )
            if is_ruled:
                tags: list[str] = []
                if rule.mode == "delta":
                    tags.append("delta")
                elif rule.numeric:
                    tags.append("新值")
                if rule.unit not in ("无单位",):
                    tags.append(rule.unit)
                if rule.bounds is not None:
                    tags.append(f"{rule.bounds[0]:g}..{rule.bounds[1]:g}")
                prefix = f"[{'/'.join(tags)}] " if tags else ""
                detailed[field] = prefix + rule.meaning
            elif rule.unit not in ("无单位", "量表点，原样记新值"):
                plain.append(f"{field}({rule.unit})")
            else:
                plain.append(field)
        if plain:
            detailed["_other(交新值，不交增减)"] = plain
        allowed[kind] = detailed
    return {"field_schemas": schemas, "allowed_fields": allowed}


# The writable fields and value shapes, for every call that writes a declaration.
FIELD_TABLE: Item = _compact_fields()

INSTRUCTIONS = """你是御前召对的转译官。退朝后通读整夜已落账的全部轮次，一夜只交一次声明。
decrees 只记成了的旨意，含义见成旨。
皇帝若只交代本月已准拨款的执行细节，且明言「不另增银两」，不得再记一道拨款旨意。
text 保留圣旨定稿全文，不改写、不摘要。origin、people、endorsements、interim 按字段说明填写。
旨意按字段声明 secret 与成旨 turn，记背书与 interim；不带交办或拨款载荷，不预先执行退朝后才办的后果。
当场已经发生的事实用 facts：哪个实体、是否新建、字段变更列表、一段文字。不分类，不设动作枚举。
只记今夜新发生的实况，不把上月旧闻、档案履历或大臣奏报中的说法当成今夜已经发生的事实。
是待执行旨意还是当场实况，照整夜戏文判断；未认可的拟旨不能当成已经执行的事实。
名字用账本正名或所列别名。
戏文已经宣布任命生效、受命者当场领受的，记在任记录；赴任、查账、造炮等尚待办理，不等于已经生效的任命也留待办成时再记。尚未获准的任命不提前记。
人在外地也可以当场起复或任职；除首辅须在任阁臣外，不以在任与否限制任命，location 不因此改变。新建实体明确 create=true，已有实体用 false。
无字段变化可以只记文字；对象模型之外的伤情等记入所涉实体履历，不长新字段。
在场进出归场景名单工具，退朝归场景退朝工具；不声明进出、退朝、说话人分段、可闻性或御前主角。
没有的项目交空列表，不凭空增添。
"""


# Content catalogues the month accounts and levy timeline iterate: only the
# imported rows exist, so a declaration may change them but never add one.
CATALOGUES = {"historical_event", "fiscal", "account", "office", "territory", "incumbency"}


def check(ledger: Ledger, out: Declaration, decrees: Sequence[Item] = ()) -> None:
    fields = FIELDS_BY_KIND
    for i, fact in enumerate(out.facts):
        path = f"facts[{i}]"
        if fact.entity_type not in fields:
            fail(
                path + ".entity_type",
                fact.entity_type,
                list(fields),
                "entity_type 改成 expected 里的类型，重交整份。",
            )
        if fact.create and fact.entity_type in CATALOGUES:
            key = reference_key(ledger, fact.entity_type, fact.entity) or fact.entity
            fail(
                path + ".create",
                True,
                {"create": False, **name_expected(ledger, fact.entity_type, key)},
                "这类实体不能新建。create 改 false，按 expected 类别用 read_records 查正名或参考候选核对 entity，重交整份。",
            )
        if fact.create and not fact.entity.strip():
            fail(path + ".entity", fact.entity, "非空白的新实体名", "新建实体须填写名字，补上 entity，重交整份。")
        check_changes(fact, i)
    check_decree_links(out, len(decrees))
    for i, fact in enumerate(out.facts):
        if fact.entity_type == "incumbency":
            check_appointment(ledger, out, i)
        else:
            key = reference_key(ledger, fact.entity_type, fact.entity, out.facts[:i])
            if (key is not None) == fact.create:
                fail(
                    f"facts[{i}].entity", key or fact.entity,
                    {"create": key is None, **name_expected(ledger, fact.entity_type, key or fact.entity)},
                    "按 expected 类别用 read_records 查正名或参考候选核对 entity 与 create；确无该实体不得换成另一实体，重交整份。",
                )
            if key is not None:
                fact.entity = key
    check_fiscal(out, ledger)
    check_references(out, ledger)
    check_rules(out, ledger)


def check_funding(out: Declaration, ledger: Ledger, expenses: dict[str, str]) -> dict[str, list[str | Item]]:
    accounts = changed_entities(out.facts, "account", "payment_order")
    funding = {r["key"]: r["funding"] for r in ledger.entities(kind="affair", query=ENTITY_ROWS.with_only_columns(
        E.key, E.data["monthly_funding"].label("funding"),
    ).where(E.data["monthly_funding"]["account"].as_string().in_(accounts)))} if accounts else {}
    for i, j, key, change in (
        (i, j, f.entity, c) for i, f in enumerate(out.facts) if f.entity_type == "affair"
        for j, c in enumerate(f.changes) if c.field == "monthly_funding"
    ):
        account = require_reference(ledger, ("account", change.value["account"]),
                                    f"facts[{i}].changes[{j}].value.account", "出款库用账本正名，重交整份。")
        change.value = funding[key] = {**change.value, "account": account}
    if not accounts:
        return {}
    orders: dict[str, list[str | Item]] = {account: [] for account in accounts}
    for key, account in expenses.items():
        if account in orders:
            orders[account].append(key)
    if "国库" in orders:
        orders["国库"].append("军饷")
    for key, grant in funding.items():
        if grant["account"] in orders:
            orders[grant["account"]].append(funding_recipient(key))
    return orders


def check_fiscal(out: Declaration, ledger: Ledger) -> None:
    fields = {(f.entity_type, c.field) for f in out.facts for c in f.changes}
    columns = {
        ("fiscal", "value"): ("budget_role",),
        ("fiscal", "payment_policy"): ("direction",),
        ("account", "payment_order"): ("direction", "account"),
    }
    needed = dict.fromkeys(key for field in columns if field in fields for key in columns[field])
    config: Sequence[Item] = ledger.entities(kind="fiscal", query=ENTITY_ROWS.with_only_columns(
        E.key, *(E.data[key].as_string().label(key) for key in needed),
    )) if needed else []
    expenses: dict[str, str] = {r["key"]: r.get("account", "") for r in config if r.get("direction") == "expense"}
    orders = check_funding(out, ledger, expenses)
    # A fiscal lever only on an entity the month accounts read it from.
    fiscal = func.json_each(E.data, "$.fiscal").table_valued("key")
    targets = {
        ("fiscal", "value"): levers(config) if ("fiscal", "value") in fields else [],
        ("fiscal", "payment_policy"): list(expenses),
        ("account", "army_order"): ["国库"],
        ("region", "fiscal_surcharge"): [
            r["key"] for r in ledger.entities(kind="region", query=ENTITY_ROWS.with_only_columns(
                E.key, type_coerce(func.json_group_array(fiscal.c.key), JSON).label("fiscal_keys"),
            ).join(fiscal, true()).group_by(E.id)) if settling(r["fiscal_keys"])
        ] if ("region", "fiscal_surcharge") in fields else [],
    }
    attributes = func.json_each(E.data).table_valued("key", "value")
    armies = [r["key"] for r in ledger.entities(kind="army", query=ENTITY_ROWS.with_only_columns(
        E.key, type_coerce(func.json_group_object(attributes.c.key, attributes.c.value), JSON).label("data"),
    ).join(attributes, attributes.c.key.in_(("owner_power", "salary_rate"))).group_by(E.id)) if payable_army(r["data"])
    ] if ("account", "army_order") in fields else []
    endings: dict[str, list[str]] = {r["key"]: r["labels"] or [] for r in ledger.entities(kind="historical_event", query=ENTITY_ROWS.with_only_columns(
        E.key, E.data["terminal_reason_labels"].label("labels"),
    ).where(E.key.in_(changed_entities(out.facts, "historical_event", "terminal_reason"))))} if ("historical_event", "terminal_reason") in fields else {}
    for i, fact in enumerate(out.facts):
        for j, change in enumerate(fact.changes):
            path = f"facts[{i}].changes[{j}]"
            allowed = targets.get((fact.entity_type, change.field))
            if allowed is not None and fact.entity not in allowed:
                fail(
                    f"facts[{i}].entity",
                    fact.entity,
                    allowed,
                    "对象改成 expected 里的正名，重交整份。",
                )
            if (fact.entity_type, change.field) == ("historical_event", "terminal_reason"):
                allowed = endings.get(fact.entity, [])
                if change.value not in allowed:
                    fail(
                        path + ".value",
                        change.value,
                        allowed,
                        "terminal_reason 改成 expected 里的结局标签，重交整份。",
                    )
            if fact.entity_type == "account" and change.field in {
                "payment_order",
                "army_order",
            }:
                choices = armies if change.field == "army_order" else orders[fact.entity]
                # A complete order: every choice exactly once.
                value = change.value
                if not (
                    isinstance(value, list)
                    and len(cast(list[Any], value)) == len(choices)
                    and all(cast(list[Any], value).count(choice) == 1 for choice in choices)
                ):
                    fail(
                        path + ".value",
                        change.value,
                        choices,
                        "按 expected 的项目引用交完整顺序，每个一次，重交整份。",
                    )


def check_appointment(ledger: Ledger, out: Declaration, i: int) -> None:
    """Staffing and territory follow the declared order and are checked when the facts land."""
    fact = out.facts[i]
    matches = office_pairs(ledger, fact.entity, out.facts)
    if (pair := office_resolution(matches)) is None:
        fail(f"facts[{i}].entity", fact.entity, office_feedback(ledger, matches),
             "按 expected 核对官名与属地；用 read_records 查询，须带属地时写候选属地全名，重交整份。")
    fact.entity = incumbency_record(pair, [])[0]
    for j, change in enumerate(fact.changes):
        if change.field not in APPOINTMENT_ROLES:
            if not pair[1]:
                fail(f"facts[{i}].entity_type", fact.entity_type, "office", "京官员额改用 office.multiple，重交整份。")
            continue
        path = f"facts[{i}].changes[{j}].value"
        for k, person in enumerate(change.value):
            change.value[k] = require_reference(ledger, ("person", person), f"{path}[{k}]",
                                                "在任者用 read_records 查 person 正名，重交整份。", out.facts[:i])


def check_references(out: Declaration, ledger: Ledger) -> None:
    for i, fact in enumerate(out.facts):
        for j, change in enumerate(fact.changes):
            path = f"facts[{i}].changes[{j}].value"
            kind = REFERENCES.get((fact.entity_type, change.field))
            if isinstance(kind, tuple):
                change.value = require_location(ledger, (kind, change.value), path, out.facts)
            elif kind and change.value != "":
                change.value = require_reference(ledger, (kind, change.value), path, REFERENCE_ACTION, out.facts)
    for i, report in enumerate(out.reports):
        report.entity = require_reference(
            ledger, (report.entity_type, report.entity), f"reports[{i}].entity",
            "按 expected 类别用 read_records 查正名或参考候选填写 entity，重交整份。确无该实体不得换成另一实体。", out.facts,
        )
    if isinstance(out, NightDeclaration):
        for i, decree in enumerate(out.decrees):
            for j, person in enumerate(decree.people):
                decree.people[j] = require_reference(ledger, ("person", person), f"decrees[{i}].people[{j}]", MEMBER_ACTION, out.facts)


def declaration_agent(instructions: str) -> Agent[TranslationMaterials, Translation]:
    def accept(ctx: RunContext[TranslationMaterials], out: NightDeclaration):
        ledger = ctx.deps.ledger
        check(ledger, out)
        return prepare(ledger, out, ctx.deps.source)

    agent = Agent(
        tools=[read_records],
        name=NightDeclaration.__name__,
        deps_type=TranslationMaterials,
        output_type=PromptedOutput(accept),
        instructions=instructions + "\n" + APPOINTMENT_RULES + "\n输入 catalogue 是根目录；需要核对官名、地名、别名、所属衙门或员额时，用 read_records 带类 office、territory 或正名查询；空参查根目录，按目录下钻，next 续页，字段的 read 续取长文本。",
        retries=1,
    )

    return agent


async def translate(
    agent: Agent[TranslationMaterials, Translation],
    prompt: str,
    materials: TranslationMaterials,
    model: Model,
) -> Translation | Unhandled:
    inputs = json.dumps(
        {
            "catalogue": materials.court.read.query(materials.identity),
            **FIELD_TABLE,
        },
        ensure_ascii=False,
    )
    with capture_run_messages() as messages:
        try:
            return (
                await invoke(
                    agent, "请按 JSON schema 提交完整声明。\n" + prompt,
                    deps=materials, model=model, instructions=inputs,
                )
            ).output
        except UnexpectedModelBehavior as exhausted:
            if not isinstance(exhausted.__cause__, ToolRetryError):
                raise
            last = next(m for m in reversed(messages) if isinstance(m, ModelResponse))
            # The prompted output function is the only ToolRetryError source here; tools raise their own errors.
            retry = exhausted.__cause__.tool_retry
            assert isinstance(retry, RetryFeedbackPart)
            return Unhandled(model_text=last.text or "", failure_point=retry.model_response())
