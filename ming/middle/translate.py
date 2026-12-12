"""One retry owner for declarations. Exhaustion alone becomes an unhandled fact."""

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import JSON, func, tuple_, type_coerce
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
from ming.middle.fiscal import OUTPUT_METRICS, SETTLEMENT, levers, payable_army
from ming.middle.declaration import (
    FIELD_SCHEMAS,
    Change,
    Declaration,
    EntityRef,
    Fact,
    NightDeclaration,
    Unhandled,
)
from ming.middle.queries import CATALOGUE
from ming.middle.opening import REFERENCES
from ming.middle.appointments import OFFICE_ROWS, APPOINTMENT_ROLES, Resolved, Rows, incumbency_record, resolve_names
from ming.middle.rules import check_rules, fail, name_expected, owned
from ming.middle.dispatch import DeclarationRecords, Translation, prepare
from ming.middle.records import TranslationMaterials, read_records
from ming.middle.invoke import invoke
from ming.middle.fields import FIELDS_BY_KIND

APPOINTMENT_RULES = """任免只声明 incumbency：entity 用史书官名（京官如户部右侍郎、南京户部尚书；外官如陕西巡抚、保定府新城县知县），create=false。官职、属地由目录正名或别名精确解析，同名属地须带上级全名。holders、acting 按字段表填写。外官须带属地。首次任职由引擎创建在任记录；人物不存 office、office_region、office_type 等任职字段。
升转新实职即离原任；旨里写明兼领、仍管的才保留旧职。没有兼领、仍管时，在同份声明里从原任 holders 去掉此人；旧职本来无在任记录不必声明。新官替换同官同地原任，不动同官别地。任免不改变人物状态、所在、在场或行程。罢去全部官职时，在同份声明中把罢官原因写进此人的 identity_description 作为处境。
尚书现任只算掌部的一员；阁臣的尚书兼衔只记身份与履历文字，不写入在任记录。内阁首辅为单员职务，须为在任阁臣；同份声明可先任大学士再任首辅。离开全部阁职时同时卸首辅，新首辅只替原首辅这一职、不免其大学士。次辅只记身份。"""

INSTRUCTIONS = """你是御前召对的转译官。退朝后通读整夜已落账的全部轮次，一夜只交一次声明。
decrees 只记成了的旨意，含义见成旨。
text 保留圣旨定稿全文，不改写、不摘要。origin、people、endorsements、interim 按字段说明填写。
旨意按字段声明 secret 与成旨 turn，记背书与 interim；不带交办或拨款载荷，不预先执行待月末办理的后果。
当场已经发生的事实用 facts：哪个实体、是否新建、字段变更列表、一段文字。不分类，不设动作枚举。
只记今夜新发生的实况，不把邸报旧事、档案履历或大臣奏报中的说法当成今夜已经发生的事实。
是待执行旨意还是当场实况，照整夜戏文判断；未认可的拟旨不能当成已经执行的事实。
名字用账本正名或所列别名。
戏文已经宣布任命生效、受命者当场领受的，记在任记录；赴任、查账、造炮等尚待办理，不等于已经生效的任命也要等到月末。尚未获准的任命不提前记。
人在外地也可以当场起复或任职；除首辅须在任阁臣外，不以在任与否限制任命，location 不因此改变。新建实体明确 create=true，已有实体用 false。
无字段变化可以只记文字；对象模型之外的伤情等记入所涉实体履历，不长新字段。
奏报与公开说法单列 reports，只交实体、文字和 audience；facts 只记物理实况。
在场进出归场景名单工具，退朝归场景退朝工具；不声明进出、退朝、说话人分段、可闻性或御前主角。
没有的项目交空列表，不凭空增添。
"""


# Content catalogues the month accounts and levy timeline iterate: only the
# imported rows exist, so a declaration may change them but never add one.
CATALOGUES = {"historical_event", "fiscal", "account", "office", "territory", "incumbency"}


def declaration_records(ledger: Ledger, out: Declaration | Unhandled, *, normalized: bool = False) -> DeclarationRecords:
    """Check a fresh declaration or recover the keys of an already checked one."""
    if isinstance(out, Unhandled):
        return DeclarationRecords({}, {})
    requested: dict[str, set[str]] = {}
    counterparts = (c.counterpart for f in out.facts for c in f.changes if c.counterpart is not None)
    for ref in (*out.facts, *out.reports, *counterparts):
        requested.setdefault(ref.entity_type, set()).add(ref.entity)
    for fact in out.facts:
        if fact.affair is not None:
            requested.setdefault("affair", set()).add(fact.affair)
    references: FieldReferences = ([], []) if normalized else field_names(out, requested)
    rows: Rows = {row["kind"]: {} for row in ledger.read(CATALOGUE)} if any(requested.values()) else {}
    if normalized:
        for fact in out.facts:
            register_target(rows, fact)
            if fact.entity_type == "incumbency" and fact.changes:
                requested.setdefault("office", set()).add(rows["incumbency"][fact.entity]["data"]["office"])
        keys = [(kind, key) for kind, values in requested.items() if kind in rows for key in values]
        if keys:
            for row in ledger.read(ENTITY_ROWS.with_only_columns(
                E.kind, E.key, E.id, E.data["department"].as_string().label("department"),
            ).where(tuple_(E.kind, E.key).in_(keys))):
                rows[row["kind"]][row["key"]] = row
        return DeclarationRecords(rows, {})
    resolved = resolve_names(ledger, requested, rows)
    # Raw incumbency keys bypass title resolution. Only a role change needs the office itself.
    missing = {seat["office"] for f in out.facts if f.entity_type == "incumbency" and f.changes
               if (seat := resolved["incumbency", f.entity][1].get("vacancy"))} - rows.get("office", {}).keys()
    if missing:
        for row in ledger.entities(kind="office", query=OFFICE_ROWS.where(E.key.in_(missing))):
            rows["office"][row["key"]] = row
    check(ledger, out, rows, resolved, references)
    return DeclarationRecords(rows, resolved)


FieldReferences = tuple[list[tuple[str, str, Change]], list[tuple[str, Any]]]


def field_names(out: Declaration, requested: dict[str, set[str]]) -> FieldReferences:
    references: list[tuple[str, str, Change]] = []
    groups: list[tuple[str, Any]] = []
    people = requested.setdefault("person", set())
    for i, fact in enumerate(out.facts):
        for j, change in enumerate(fact.changes):
            field = fact.entity_type, change.field
            value = change.value
            if field == ("affair", "monthly_funding") and isinstance(value, dict):
                account = cast(Item, value).get("account")
                if isinstance(account, str):
                    requested.setdefault("account", set()).add(account)
            if field == ("decree", "people") or fact.entity_type == "incumbency" and change.field in APPOINTMENT_ROLES:
                if fact.entity_type == "decree":
                    groups.append((f"facts[{i}].changes[{j}].value", change.value))
                if isinstance(value, list):
                    people.update(p for p in cast(list[Any], value) if isinstance(p, str))
            kind = REFERENCES.get(field)
            if kind is not None and (change.field == "location" or value != ""):
                references.append((f"facts[{i}].changes[{j}].value", kind, change))
                if isinstance(value, str):
                    requested.setdefault(kind, set()).add(value)
    if isinstance(out, NightDeclaration):
        for i, decree in enumerate(out.decrees):
            groups.append((f"decrees[{i}].people", decree.people))
            people.update(decree.people)
            if decree.secret and decree.handler is not None:
                people.add(decree.handler)
            people.update(e.endorser for e in decree.endorsements if e.form != "御笔手敕")
    return references, groups


def register_target(rows: Rows, fact: Fact, vacancy: Item | None = None) -> None:
    """Only archived declarations lack the spelling resolution for a first appointment."""
    if fact.create:
        rows.setdefault(fact.entity_type, {})[fact.entity] = {"data": {}}
    elif fact.entity_type == "incumbency" and fact.entity not in rows.setdefault("incumbency", {}):
        if vacancy is None:
            _, vacancy = incumbency_record(fact.entity, [])
        rows["incumbency"][fact.entity] = {"data": vacancy}


def check(ledger: Ledger, out: Declaration, rows: Rows, resolved: Resolved, references: FieldReferences) -> None:
    fields = FIELDS_BY_KIND
    for i, fact in enumerate(out.facts):
        path = f"facts[{i}]"
        found: Item = {}
        if fact.entity_type != "incumbency":
            fact.entity, found = resolved[fact.entity_type, fact.entity]
        known = rows.get(fact.entity_type, {})
        if fact.entity_type not in fields:
            fail(
                path + ".entity_type",
                fact.entity_type,
                list(fields),
                "entity_type 改成 expected 里的类型，重交整份。",
            )
        if fact.create and fact.entity_type in CATALOGUES:
            fail(
                path + ".create",
                True,
                {"create": False, **name_expected(ledger, fact.entity_type, fact.entity, rows, found)},
                "这类实体不能新建。create 改 false，按 expected 类别用 read_records 查正名或参考候选核对 entity，重交整份。",
            )
        if fact.entity_type == "incumbency":
            check_appointment(fact, path, rows, resolved)
        elif (fact.entity in known) == fact.create:
            fail(
                path + ".entity",
                fact.entity,
                {"create": fact.entity not in known, **name_expected(ledger, fact.entity_type, fact.entity, rows, found)},
                "按 expected 类别用 read_records 查正名或参考候选核对 entity 与 create；确无该实体不得换成另一实体，重交整份。",
            )
        if fact.create:
            register_target(rows, fact)
            found[fact.entity] = []
        for j, change in enumerate(fact.changes):
            if change.field not in fields[fact.entity_type]:
                fail(
                    f"{path}.changes[{j}].field",
                    change.field,
                    sorted(fields[fact.entity_type]),
                    "field 改成 expected 里的字段名，重交整份。",
                )
    check_fiscal(ledger, out, rows, resolved)
    check_references(out, ledger, rows, resolved, references)
    check_rules(ledger, out, rows, resolved)


def check_funding(ledger: Ledger, out: Declaration, rows: Rows, resolved: Resolved) -> dict[str, str]:
    accounts = {f.entity for f in out.facts if f.entity_type == "account"
                and any(c.field == "payment_order" for c in f.changes)}
    source = E.data["monthly_funding"]["account"].as_string()
    funding = {r["key"]: r["account"] for r in ledger.entities(kind="affair", query=ENTITY_ROWS.with_only_columns(
        E.key, source.label("account"),
    ).where(source.in_(accounts)))} if accounts else {}
    for i, j, fact, change in (
        (i, j, fact, change) for i, fact in enumerate(out.facts) if fact.entity_type == "affair"
        for j, change in enumerate(fact.changes) if change.field == "monthly_funding"
    ):
        account, found = resolved["account", change.value["account"]]
        if account not in rows.get("account", {}):
            fail(f"facts[{i}].changes[{j}].value.account", account, owned("account", found), "出款库用账本正名，重交整份。")
        change.value = {**change.value, "account": account}
        if accounts:
            funding[fact.entity] = account
    return funding


def check_fiscal(ledger: Ledger, out: Declaration, rows: Rows, resolved: Resolved) -> None:
    for i, j, change, schema in (
        (i, j, change, FIELD_SCHEMAS[fact.entity_type, change.field]) for i, fact in enumerate(out.facts)
        for j, change in enumerate(fact.changes) if (fact.entity_type, change.field) in FIELD_SCHEMAS
    ):
        try:
            schema.model_validate(change.value)
        except ValidationError:
            fail(f"facts[{i}].changes[{j}].value", change.value, schema.model_json_schema(),
                 f"按 expected 的 schema 修正 {change.field}，重交整份。")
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
    expenses = {r["key"]: r.get("account") for r in config if r.get("direction") == "expense"}
    funding = check_funding(ledger, out, rows, resolved)
    # A fiscal lever only on an entity the month accounts read it from.
    targets = {
        ("fiscal", "value"): levers(config) if ("fiscal", "value") in fields else [],
        ("fiscal", "payment_policy"): list(expenses),
        ("account", "army_order"): ["国库"],
        # json_type distinguishes an absent key from a JSON null, as in settling().
        ("region", "fiscal_surcharge"): [
            r["key"] for r in ledger.entities(kind="region", query=ENTITY_ROWS.with_only_columns(E.key).where(
                func.json_type(E.data, f"$.fiscal.{SETTLEMENT}").is_not(None),
            ))
        ] if ("region", "fiscal_surcharge") in fields else [],
    }
    endings: dict[str, list[str]] = {r["key"]: r["labels"] or [] for r in ledger.entities(kind="historical_event", query=ENTITY_ROWS.with_only_columns(
        E.key, E.data["terminal_reason_labels"].label("labels"),
    ).where(E.key.in_([f.entity for f in out.facts if f.entity_type == "historical_event"
                      and any(c.field == "terminal_reason" for c in f.changes)])))} if ("historical_event", "terminal_reason") in fields else {}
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
            if (fact.entity_type, change.field) == ("building", "output_metric"):
                if change.value not in OUTPUT_METRICS:
                    fail(
                        path + ".value",
                        change.value,
                        OUTPUT_METRICS,
                        "output_metric 改成 expected 里的计量，重交整份。",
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
                if change.field == "army_order" and ("army", "army_order") not in targets:
                    attributes = func.json_each(E.data).table_valued("key", "value")
                    targets["army", "army_order"] = [r["key"] for r in ledger.entities(kind="army", query=ENTITY_ROWS.with_only_columns(
                        E.key, type_coerce(func.json_group_object(attributes.c.key, attributes.c.value), JSON).label("data"),
                    ).join(attributes, attributes.c.key.in_(("owner_power", "salary_rate"))).group_by(E.id)) if payable_army(r["data"])]
                choices = (
                    targets["army", "army_order"] if change.field == "army_order"
                    else [
                        key
                        for key, account in expenses.items()
                        if account == fact.entity
                    ]
                    + (["军饷"] if fact.entity == "国库" else [])
                    + [EntityRef(entity_type="affair", entity=key).model_dump()
                       for key, account in funding.items() if account == fact.entity]
                )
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


def check_appointment(fact: Fact, path: str, rows: Rows, resolved: Resolved) -> None:
    key, resolution = resolved["incumbency", fact.entity]
    if resolution["status"] != "resolved":
        fail(path + ".entity", fact.entity, resolution, "按 expected 核对官名与属地；用 read_records 查询，须带属地时写候选属地全名，重交整份。")
    office = resolution["vacancy"]["office"]
    fact.entity = key
    for j, change in enumerate(fact.changes):
        if change.field not in APPOINTMENT_ROLES:
            continue
        field = f"{path}.changes[{j}].value"
        value: Any = change.value
        if not isinstance(value, list) or not all(isinstance(p, str) for p in cast(list[Any], value)):
            fail(field, change.value, {"type": "array", "items": {"type": "string"}}, "holders 写完整人名名单，重交整份。")
        members = [resolved["person", person] for person in cast(list[str], value)]
        change.value = holders = [person for person, _ in members]
        if not rows["office"][office]["multiple"] and len(holders) > 1:
            fail(field, holders, {"maxItems": 1}, "一员只能任一人，重交整份。")
        for k, person in enumerate(holders):
            if person not in rows.get("person", {}):
                fail(f"{field}[{k}]", person, owned("person", members[k][1]), "在任者用 read_records 查 person 正名，重交整份。")
    register_target(rows, fact, resolution["vacancy"])


def check_references(out: Declaration, ledger: Ledger, rows: Rows, resolved: Resolved, references: FieldReferences) -> None:
    fields, people = references
    for path, kind, change in fields:
        change.value, found = resolved[kind, change.value] if isinstance(change.value, str) else (change.value, {})
        if not isinstance(change.value, str) or change.value not in rows.get(kind, {}):
            fail(path, change.value, owned(kind, found),
                 "按 expected 类别用 read_records 查正名或参考候选填写 value，重交整份。确无该实体不得换成另一实体。")
    for i, report in enumerate(out.reports):
        report.entity, found = resolved[report.entity_type, report.entity]
        if report.entity not in rows.get(report.entity_type, {}):
            fail(
                f"reports[{i}].entity",
                report.entity,
                name_expected(ledger, report.entity_type, report.entity, rows, found),
                "按 expected 类别用 read_records 查正名或参考候选填写 entity，重交整份。确无该实体不得换成另一实体。",
            )
    for path, value in people:
        if not isinstance(value, list):
            fail(
                path,
                value,
                owned("person", {}),
                "people 改成名单，用 read_records 查 person 正名填入成员，重交整份。",
            )
        members = cast(list[Any], value)
        for i, person in enumerate(members):
            person, found = resolved["person", person] if isinstance(person, str) else (person, {})
            members[i] = person
            if not isinstance(person, str) or person not in rows.get("person", {}):
                fail(f"{path}[{i}]", person, owned("person", found),
                     "people 里的名字用 read_records 查 person 正名，重交整份。确无此人不得换成另一人。")


def declaration_agent(
    output_type: type[Declaration],
    instructions: str,
) -> Agent[TranslationMaterials, Translation]:
    def accept(ctx: RunContext[TranslationMaterials], out: Declaration):
        ledger = ctx.deps.ledger
        records = declaration_records(ledger, out)
        return prepare(ledger, out, ledger.get(ctx.deps.source), records, ctx.deps.turns)

    # The same output function accepts this call's specific declaration schema.
    accept.__annotations__["out"] = output_type

    agent = Agent(
        tools=[read_records],
        name=output_type.__name__,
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
            "field_schemas": {schema.__name__: schema.model_json_schema() for schema in dict.fromkeys(FIELD_SCHEMAS.values())},
            "allowed_fields": {
                kind: {field: asdict(rule) for field, rule in rules.items()}
                for kind, rules in FIELDS_BY_KIND.items()
            },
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
