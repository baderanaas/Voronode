"""
Fixed, user-scoped Cypher queries for CypherQueryTool.

The LLM never writes Cypher. It picks a template by name and fills in typed
parameters; each template binds every Invoice, Contract, Budget and BudgetLine
it touches to $user_id, which callers always supply from the authenticated
user and which no template accepts as a parameter.

Contractor, Project and LineItem nodes carry no user_id. Templates only reach
them through the caller's own invoices or contracts, or read the project
fields stored on the caller's Contract and Budget nodes.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Literal, Optional, Type, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCOPED_LABELS = ("Invoice", "Contract", "Budget", "BudgetLine")


class TemplateParams(BaseModel):
    """Base for template parameters. Unknown parameters (including user_id) are dropped."""

    model_config = ConfigDict(extra="ignore")

    limit: int = Field(100, ge=1, le=500, description="Maximum rows to return (1-500)")

    @field_validator("limit", mode="before")
    @classmethod
    def _clamp_limit(cls, value: Any) -> Any:
        """Clamp out-of-range limits instead of rejecting the whole selection."""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(1, min(500, int(value)))
        return value


class FindInvoicesParams(TemplateParams):
    invoice_number: Optional[str] = Field(None, description="Exact invoice number")
    contractor_name: Optional[str] = Field(
        None, description="Part of the contractor name (case-insensitive)"
    )
    contract_id: Optional[str] = Field(None, description="Exact contract ID")
    project_id: Optional[str] = Field(None, description="Exact project ID")
    status: Optional[str] = Field(None, description="Invoice status, e.g. pending, paid")
    min_amount: Optional[float] = Field(None, description="Minimum invoice amount")
    max_amount: Optional[float] = Field(None, description="Maximum invoice amount")
    date_from: Optional[date] = Field(None, description="Invoice date on or after (YYYY-MM-DD)")
    date_to: Optional[date] = Field(None, description="Invoice date on or before (YYYY-MM-DD)")
    overdue_only: bool = Field(False, description="Only unpaid invoices past their due date")
    has_contract: Optional[bool] = Field(
        None, description="true: only invoices linked to a contract; false: only unlinked ones"
    )
    order_by: Literal["amount", "date", "due_date"] = Field("amount", description="Sort field")
    descending: bool = Field(True, description="Sort largest/latest first")


class InvoiceDetailsParams(TemplateParams):
    invoice_number: str = Field(..., description="Exact invoice number")


class InvoiceTotalsParams(TemplateParams):
    group_by: Literal["contractor", "project", "contract", "month", "status"] = Field(
        ..., description="Dimension to group invoice totals by"
    )
    date_from: Optional[date] = Field(None, description="Invoice date on or after (YYYY-MM-DD)")
    date_to: Optional[date] = Field(None, description="Invoice date on or before (YYYY-MM-DD)")
    order_by: Literal["total_amount", "invoice_count", "average_amount"] = Field(
        "total_amount", description="Sort field"
    )
    descending: bool = Field(True, description="Sort largest first")


class FindContractsParams(TemplateParams):
    contract_id: Optional[str] = Field(None, description="Exact contract ID")
    contractor_name: Optional[str] = Field(
        None, description="Part of the contractor name (case-insensitive)"
    )
    project_id: Optional[str] = Field(None, description="Exact project ID")
    min_value: Optional[float] = Field(None, description="Minimum contract value")
    active_on: Optional[date] = Field(
        None, description="Only contracts whose start/end dates include this date (YYYY-MM-DD)"
    )
    order_by: Literal["value", "percent_billed", "remaining_value", "end_date"] = Field(
        "value", description="Sort field"
    )
    descending: bool = Field(True, description="Sort largest/latest first")


class BudgetOverviewParams(TemplateParams):
    project_id: Optional[str] = Field(None, description="Exact project ID")
    over_budget_only: bool = Field(
        False, description="Only budgets whose spend or invoiced amount exceeds the allocation"
    )


class BudgetLinesParams(TemplateParams):
    project_id: Optional[str] = Field(None, description="Exact project ID")
    budget_id: Optional[str] = Field(None, description="Exact budget ID")
    cost_code: Optional[str] = Field(None, description="Exact cost code")
    over_budget_only: bool = Field(False, description="Only lines where spent > allocated")
    min_utilization_percent: Optional[float] = Field(
        None, description="Only lines with spent/allocated at or above this percentage"
    )


class LineItemsParams(TemplateParams):
    invoice_number: Optional[str] = Field(None, description="Exact invoice number")
    cost_code: Optional[str] = Field(None, description="Exact cost code")
    description_contains: Optional[str] = Field(
        None, description="Part of the line item description (case-insensitive)"
    )
    contractor_name: Optional[str] = Field(
        None, description="Part of the contractor name (case-insensitive)"
    )
    project_id: Optional[str] = Field(None, description="Exact project ID")
    min_total: Optional[float] = Field(None, description="Minimum line item total")


class SpendByCostCodeParams(TemplateParams):
    project_id: Optional[str] = Field(None, description="Exact project ID")
    date_from: Optional[date] = Field(None, description="Invoice date on or after (YYYY-MM-DD)")
    date_to: Optional[date] = Field(None, description="Invoice date on or before (YYYY-MM-DD)")


class ContractorSummaryParams(TemplateParams):
    contractor_name: Optional[str] = Field(
        None, description="Part of the contractor name (case-insensitive)"
    )


class ProjectSummaryParams(TemplateParams):
    project_id: Optional[str] = Field(None, description="Exact project ID")


class PortfolioSummaryParams(TemplateParams):
    pass


_DATE_FILTERS = """
  AND ($date_from IS NULL OR i.date >= date($date_from))
  AND ($date_to IS NULL OR i.date <= date($date_to))"""

_OWN_CONTRACT = """
OPTIONAL MATCH (i)-[:BILLED_AGAINST]->(ct:Contract)
WHERE ct.user_id = $user_id"""


@dataclass(frozen=True)
class QueryTemplate:
    name: str
    description: str
    params: Type[TemplateParams]
    cypher: str
    order_by: Dict[str, str] = field(default_factory=dict)

    def build(self, params: TemplateParams, user_id: str) -> tuple[str, Dict[str, Any]]:
        """Return the Cypher text and parameters for one run."""
        cypher = self.cypher
        if self.order_by:
            direction = "DESC" if getattr(params, "descending", True) else "ASC"
            sort_key = self.order_by[getattr(params, "order_by")]
            cypher = cypher.replace("__ORDER__", f"{sort_key} {direction}")
        values = params.model_dump(mode="json", exclude={"order_by", "descending"})
        values["user_id"] = user_id
        return cypher, values


TEMPLATES: Dict[str, QueryTemplate] = {
    t.name: t
    for t in [
        QueryTemplate(
            name="find_invoices",
            description=(
                "List invoices filtered by number, contractor, contract, project, status, "
                "amount range, date range, overdue, or whether a contract is linked; sorted."
            ),
            params=FindInvoicesParams,
            cypher="""
MATCH (i:Invoice)
WHERE i.user_id = $user_id
  AND ($invoice_number IS NULL OR i.invoice_number = $invoice_number)
  AND ($status IS NULL OR toLower(i.status) = toLower($status))
  AND ($min_amount IS NULL OR i.amount >= $min_amount)
  AND ($max_amount IS NULL OR i.amount <= $max_amount)"""
            + _DATE_FILTERS
            + """
  AND (NOT $overdue_only OR (i.due_date < date() AND toLower(coalesce(i.status, '')) <> 'paid'))
OPTIONAL MATCH (co:Contractor)-[:ISSUED]->(i)"""
            + _OWN_CONTRACT
            + """
WITH i, co, ct
WHERE ($contractor_name IS NULL OR toLower(co.name) CONTAINS toLower($contractor_name))
  AND ($contract_id IS NULL OR ct.contract_id = $contract_id)
  AND ($project_id IS NULL OR ct.project_id = $project_id)
  AND ($has_contract IS NULL OR (ct IS NOT NULL) = $has_contract)
RETURN i.invoice_number AS invoice_number, i.date AS date, i.due_date AS due_date,
       i.amount AS amount, i.status AS status, co.name AS contractor,
       ct.contract_id AS contract_id, ct.project_id AS project_id
ORDER BY __ORDER__
LIMIT $limit
""",
            order_by={"amount": "amount", "date": "date", "due_date": "due_date"},
        ),
        QueryTemplate(
            name="invoice_details",
            description="One invoice with its contractor, contract and all line items.",
            params=InvoiceDetailsParams,
            cypher="""
MATCH (i:Invoice)
WHERE i.user_id = $user_id AND i.invoice_number = $invoice_number
OPTIONAL MATCH (co:Contractor)-[:ISSUED]->(i)"""
            + _OWN_CONTRACT
            + """
OPTIONAL MATCH (i)-[:CONTAINS_ITEM]->(li:LineItem)
WITH i, co, ct, collect(li {.description, .cost_code, .quantity, .unit_price, .total}) AS line_items
RETURN i.invoice_number AS invoice_number, i.date AS date, i.due_date AS due_date,
       i.amount AS amount, i.status AS status, co.name AS contractor,
       ct.contract_id AS contract_id, ct.project_id AS project_id, line_items
LIMIT $limit
""",
        ),
        QueryTemplate(
            name="invoice_totals",
            description=(
                "Count, total, average and largest invoice amount grouped by contractor, "
                "project, contract, month or status; optional date range."
            ),
            params=InvoiceTotalsParams,
            cypher="""
MATCH (i:Invoice)
WHERE i.user_id = $user_id"""
            + _DATE_FILTERS
            + """
OPTIONAL MATCH (co:Contractor)-[:ISSUED]->(i)"""
            + _OWN_CONTRACT
            + """
WITH CASE $group_by
       WHEN 'contractor' THEN co.name
       WHEN 'project' THEN ct.project_id
       WHEN 'contract' THEN ct.contract_id
       WHEN 'month' THEN substring(toString(i.date), 0, 7)
       ELSE i.status
     END AS grp, i
WITH grp, collect(DISTINCT i) AS invoices
WITH grp, size(invoices) AS invoice_count,
     reduce(total = 0.0, x IN invoices | total + coalesce(x.amount, 0)) AS total_amount,
     reduce(top = 0.0, x IN invoices | CASE WHEN coalesce(x.amount, 0) > top THEN x.amount ELSE top END) AS max_amount
RETURN grp AS group_key, invoice_count, total_amount,
       CASE WHEN invoice_count > 0 THEN total_amount / invoice_count END AS average_amount,
       max_amount
ORDER BY __ORDER__
LIMIT $limit
""",
            order_by={
                "total_amount": "total_amount",
                "invoice_count": "invoice_count",
                "average_amount": "average_amount",
            },
        ),
        QueryTemplate(
            name="find_contracts",
            description=(
                "List contracts with value, amount billed to date, remaining value and "
                "percent billed; filter by contract, contractor, project, value, active date."
            ),
            params=FindContractsParams,
            cypher="""
MATCH (ct:Contract)
WHERE ct.user_id = $user_id
  AND ($contract_id IS NULL OR ct.contract_id = $contract_id)
  AND ($contractor_name IS NULL OR toLower(ct.contractor_name) CONTAINS toLower($contractor_name))
  AND ($project_id IS NULL OR ct.project_id = $project_id)
  AND ($min_value IS NULL OR ct.value >= $min_value)
  AND ($active_on IS NULL OR (ct.start_date <= date($active_on) AND ct.end_date >= date($active_on)))
OPTIONAL MATCH (i:Invoice)-[:BILLED_AGAINST]->(ct)
WHERE i.user_id = $user_id
WITH ct, collect(DISTINCT i) AS invoices
WITH ct, size(invoices) AS invoice_count,
     reduce(total = 0.0, x IN invoices | total + coalesce(x.amount, 0)) AS billed
RETURN ct.contract_id AS contract_id, ct.contractor_name AS contractor,
       ct.project_id AS project_id, ct.project_name AS project_name,
       ct.value AS value, billed AS billed_to_date, ct.value - billed AS remaining_value,
       CASE WHEN ct.value > 0 THEN round(100.0 * billed / ct.value, 2) END AS percent_billed,
       invoice_count, ct.retention_rate AS retention_rate,
       ct.start_date AS start_date, ct.end_date AS end_date,
       ct.approved_cost_codes AS approved_cost_codes
ORDER BY __ORDER__
LIMIT $limit
""",
            order_by={
                "value": "value",
                "percent_billed": "percent_billed",
                "remaining_value": "remaining_value",
                "end_date": "end_date",
            },
        ),
        QueryTemplate(
            name="budget_overview",
            description=(
                "Budgets per project: allocated, spent, remaining, amount invoiced against "
                "the project's contracts, and variance; optionally only over-budget ones."
            ),
            params=BudgetOverviewParams,
            cypher="""
MATCH (b:Budget)
WHERE b.user_id = $user_id
  AND ($project_id IS NULL OR b.project_id = $project_id)
OPTIONAL MATCH (i:Invoice)-[:BILLED_AGAINST]->(ct:Contract)
WHERE i.user_id = $user_id AND ct.user_id = $user_id AND ct.project_id = b.project_id
WITH b, collect(DISTINCT i) AS invoices
WITH b, reduce(total = 0.0, x IN invoices | total + coalesce(x.amount, 0)) AS invoiced
WHERE NOT $over_budget_only
   OR b.total_spent > b.total_allocated
   OR invoiced > b.total_allocated
RETURN b.budget_id AS budget_id, b.project_id AS project_id, b.project_name AS project_name,
       b.total_allocated AS allocated, b.total_spent AS spent, b.total_remaining AS remaining,
       invoiced AS invoiced_amount, b.total_spent - b.total_allocated AS variance,
       CASE WHEN b.total_allocated > 0
            THEN round(100.0 * (b.total_spent - b.total_allocated) / b.total_allocated, 2)
       END AS variance_percent
ORDER BY variance DESC
LIMIT $limit
""",
        ),
        QueryTemplate(
            name="budget_lines",
            description=(
                "Budget lines (cost codes) with allocated, spent, remaining, variance and "
                "utilization; filter by project, budget, cost code, over-budget, utilization."
            ),
            params=BudgetLinesParams,
            cypher="""
MATCH (b:Budget)-[:HAS_LINE]->(bl:BudgetLine)
WHERE b.user_id = $user_id AND bl.user_id = $user_id
  AND ($project_id IS NULL OR b.project_id = $project_id)
  AND ($budget_id IS NULL OR b.budget_id = $budget_id)
  AND ($cost_code IS NULL OR bl.cost_code = $cost_code)
WITH b, bl, bl.spent - bl.allocated AS variance,
     CASE WHEN bl.allocated > 0 THEN 100.0 * bl.spent / bl.allocated END AS utilization
WHERE (NOT $over_budget_only OR variance > 0)
  AND ($min_utilization_percent IS NULL OR utilization >= $min_utilization_percent)
RETURN b.project_id AS project_id, b.budget_id AS budget_id, bl.cost_code AS cost_code,
       bl.description AS description, bl.allocated AS allocated, bl.spent AS spent,
       bl.remaining AS remaining, variance, round(utilization, 2) AS utilization_percent
ORDER BY variance DESC
LIMIT $limit
""",
        ),
        QueryTemplate(
            name="line_items",
            description=(
                "Invoice line items filtered by invoice, cost code, description text, "
                "contractor, project or minimum total; largest first."
            ),
            params=LineItemsParams,
            cypher="""
MATCH (i:Invoice)-[:CONTAINS_ITEM]->(li:LineItem)
WHERE i.user_id = $user_id
  AND ($invoice_number IS NULL OR i.invoice_number = $invoice_number)
  AND ($cost_code IS NULL OR li.cost_code = $cost_code)
  AND ($description_contains IS NULL OR toLower(li.description) CONTAINS toLower($description_contains))
  AND ($min_total IS NULL OR li.total >= $min_total)
OPTIONAL MATCH (co:Contractor)-[:ISSUED]->(i)"""
            + _OWN_CONTRACT
            + """
WITH i, li, co, ct
WHERE ($contractor_name IS NULL OR toLower(co.name) CONTAINS toLower($contractor_name))
  AND ($project_id IS NULL OR ct.project_id = $project_id)
RETURN i.invoice_number AS invoice_number, li.description AS description,
       li.cost_code AS cost_code, li.quantity AS quantity, li.unit_price AS unit_price,
       li.total AS total, co.name AS contractor, ct.project_id AS project_id
ORDER BY total DESC
LIMIT $limit
""",
        ),
        QueryTemplate(
            name="spend_by_cost_code",
            description=(
                "Total line item spend per cost code, largest first; optional project "
                "and invoice date range."
            ),
            params=SpendByCostCodeParams,
            cypher="""
MATCH (i:Invoice)-[:CONTAINS_ITEM]->(li:LineItem)
WHERE i.user_id = $user_id"""
            + _DATE_FILTERS
            + _OWN_CONTRACT
            + """
WITH i, li, ct
WHERE $project_id IS NULL OR ct.project_id = $project_id
WITH li.cost_code AS cost_code, collect(DISTINCT li) AS items, collect(DISTINCT i) AS invoices
RETURN cost_code, size(items) AS line_item_count, size(invoices) AS invoice_count,
       reduce(total = 0.0, x IN items | total + coalesce(x.total, 0)) AS total_spent
ORDER BY total_spent DESC
LIMIT $limit
""",
        ),
        QueryTemplate(
            name="contractor_summary",
            description=(
                "Per contractor that invoiced you: invoice count, total invoiced, number "
                "and total value of your contracts with them; largest first."
            ),
            params=ContractorSummaryParams,
            cypher="""
MATCH (co:Contractor)-[:ISSUED]->(i:Invoice)
WHERE i.user_id = $user_id
  AND ($contractor_name IS NULL OR toLower(co.name) CONTAINS toLower($contractor_name))
WITH co, collect(DISTINCT i) AS invoices
OPTIONAL MATCH (co)-[:HAS_CONTRACT]->(ct:Contract)
WHERE ct.user_id = $user_id
WITH co, invoices, collect(DISTINCT ct) AS contracts
RETURN co.name AS contractor, size(invoices) AS invoice_count,
       reduce(total = 0.0, x IN invoices | total + coalesce(x.amount, 0)) AS total_invoiced,
       size(contracts) AS contract_count,
       reduce(total = 0.0, x IN contracts | total + coalesce(x.value, 0)) AS total_contract_value
ORDER BY total_invoiced DESC
LIMIT $limit
""",
        ),
        QueryTemplate(
            name="project_summary",
            description=(
                "Per project (from your contracts): contract count and value, invoice count "
                "and total invoiced, budget allocated and remaining budget."
            ),
            params=ProjectSummaryParams,
            cypher="""
MATCH (ct:Contract)
WHERE ct.user_id = $user_id
  AND ($project_id IS NULL OR ct.project_id = $project_id)
OPTIONAL MATCH (i:Invoice)-[:BILLED_AGAINST]->(ct)
WHERE i.user_id = $user_id
WITH ct.project_id AS project_id, collect(DISTINCT ct) AS contracts, collect(DISTINCT i) AS invoices
OPTIONAL MATCH (b:Budget)
WHERE b.user_id = $user_id AND b.project_id = project_id
WITH project_id, contracts, invoices, collect(DISTINCT b) AS budgets
WITH project_id, contracts, invoices,
     reduce(total = 0.0, x IN invoices | total + coalesce(x.amount, 0)) AS total_invoiced,
     reduce(total = 0.0, x IN budgets | total + coalesce(x.total_allocated, 0)) AS budget_allocated
RETURN project_id, head([c IN contracts | c.project_name]) AS project_name,
       size(contracts) AS contract_count,
       reduce(total = 0.0, x IN contracts | total + coalesce(x.value, 0)) AS total_contract_value,
       size(invoices) AS invoice_count, total_invoiced, budget_allocated,
       budget_allocated - total_invoiced AS budget_remaining
ORDER BY total_invoiced DESC
LIMIT $limit
""",
        ),
        QueryTemplate(
            name="portfolio_summary",
            description=(
                "Overall totals: invoice count, total invoiced, overdue invoices, contract "
                "count and value, budget count, allocated and spent."
            ),
            params=PortfolioSummaryParams,
            cypher="""
OPTIONAL MATCH (i:Invoice)
WHERE i.user_id = $user_id
WITH count(i) AS invoice_count, coalesce(sum(i.amount), 0) AS total_invoiced,
     sum(CASE WHEN i.due_date < date() AND toLower(coalesce(i.status, '')) <> 'paid'
              THEN 1 ELSE 0 END) AS overdue_invoice_count
OPTIONAL MATCH (ct:Contract)
WHERE ct.user_id = $user_id
WITH invoice_count, total_invoiced, overdue_invoice_count,
     count(ct) AS contract_count, coalesce(sum(ct.value), 0) AS total_contract_value
OPTIONAL MATCH (b:Budget)
WHERE b.user_id = $user_id
RETURN invoice_count, total_invoiced, overdue_invoice_count, contract_count,
       total_contract_value, count(b) AS budget_count,
       coalesce(sum(b.total_allocated), 0) AS total_budget_allocated,
       coalesce(sum(b.total_spent), 0) AS total_budget_spent
LIMIT $limit
""",
        ),
    ]
}

NO_TEMPLATE = "none"


class TemplateSelection(BaseModel):
    """LLM output: which template to run and its parameters."""

    template: str
    params: Dict[str, Any] = Field(default_factory=dict)
    reason: Optional[str] = None

    @model_validator(mode="after")
    def _check_template_and_params(self) -> "TemplateSelection":
        if self.template == NO_TEMPLATE:
            return self
        template = TEMPLATES.get(self.template)
        if template is None:
            raise ValueError(f"Unknown template '{self.template}'")
        template.params.model_validate(self.params)
        return self


def _type_label(annotation: Any) -> str:
    """Readable type for the prompt; Literal choices are listed explicitly."""
    args = [a for a in get_args(annotation) if a is not type(None)]
    if get_origin(annotation) is Literal:
        return "one of " + ", ".join(repr(a) for a in args)
    if args and len(args) == 1:
        return _type_label(args[0])
    if annotation is date:
        return "date YYYY-MM-DD"
    return getattr(annotation, "__name__", str(annotation))


def describe_templates() -> List[Dict[str, Any]]:
    """Template names, descriptions and parameter docs for the selection prompt."""
    described = []
    for template in TEMPLATES.values():
        params = []
        for name, info in template.params.model_fields.items():
            params.append(
                {
                    "name": name,
                    "type": _type_label(info.annotation),
                    "required": info.is_required(),
                    "default": None if info.is_required() else info.default,
                    "description": info.description or "",
                }
            )
        described.append(
            {"name": template.name, "description": template.description, "params": params}
        )
    return described


__all__ = [
    "NO_TEMPLATE",
    "SCOPED_LABELS",
    "TEMPLATES",
    "QueryTemplate",
    "TemplateParams",
    "TemplateSelection",
    "describe_templates",
]
