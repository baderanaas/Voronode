// Owned documents are unique per user, not globally
DROP CONSTRAINT Invoice_invoice_number_unique IF EXISTS;
DROP CONSTRAINT Contract_id_unique IF EXISTS;
DROP CONSTRAINT BudgetLine_id_unique IF EXISTS;
CREATE CONSTRAINT Invoice_invoice_number_user_id_unique IF NOT EXISTS FOR (n:Invoice) REQUIRE (n.invoice_number, n.user_id) IS UNIQUE;
CREATE CONSTRAINT Contract_id_user_id_unique IF NOT EXISTS FOR (n:Contract) REQUIRE (n.id, n.user_id) IS UNIQUE;
CREATE CONSTRAINT Contract_contract_id_user_id_unique IF NOT EXISTS FOR (n:Contract) REQUIRE (n.contract_id, n.user_id) IS UNIQUE;
CREATE CONSTRAINT BudgetLine_id_user_id_unique IF NOT EXISTS FOR (n:BudgetLine) REQUIRE (n.id, n.user_id) IS UNIQUE;
CREATE CONSTRAINT Budget_id_user_id_unique IF NOT EXISTS FOR (n:Budget) REQUIRE (n.id, n.user_id) IS UNIQUE;
CREATE INDEX Budget_project_id_idx IF NOT EXISTS FOR (n:Budget) ON (n.project_id);
