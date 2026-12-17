import pytest
from app.services.sql_validator import SQLValidationError, validate_select_sql


ALLOWED_TABLES = ["public.sales", "public.products"]
ALLOWED_SCHEMAS = ["public"]


def test_allows_valid_select_and_cte():
    sql = "SELECT region, SUM(revenue) AS total FROM public.sales GROUP BY region ORDER BY total DESC;"
    cleaned = validate_select_sql(sql, ALLOWED_TABLES, ALLOWED_SCHEMAS)
    assert cleaned.startswith("SELECT region")
    assert not cleaned.endswith(";")

    cte_sql = """
    WITH monthly AS (
      SELECT DATE_TRUNC('month', order_date) AS m, SUM(revenue) AS total
      FROM public.sales
      GROUP BY 1
    )
    SELECT m, total FROM monthly ORDER BY m
    """
    assert "WITH monthly" in validate_select_sql(cte_sql, ALLOWED_TABLES, ALLOWED_SCHEMAS)


@pytest.mark.parametrize(
    "bad_sql",
    [
        "DELETE FROM public.sales",
        "UPDATE public.sales SET revenue = 0",
        "INSERT INTO public.sales (region) VALUES ('West')",
        "DROP TABLE public.sales",
        "ALTER TABLE public.sales ADD COLUMN x INT",
        "TRUNCATE TABLE public.sales",
        "SELECT * FROM public.sales; DROP TABLE public.sales;",
        "SELECT * INTO public.backup FROM public.sales",
        "SELECT * FROM public.sales FOR UPDATE",
        "SELECT pg_sleep(10) FROM public.sales",
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM private.secret_table",
        "SELECT * FROM public.customers",
    ],
)
def test_blocks_unsafe_or_disallowed_sql(bad_sql):
    with pytest.raises(SQLValidationError):
        validate_select_sql(bad_sql, ALLOWED_TABLES, ALLOWED_SCHEMAS)
