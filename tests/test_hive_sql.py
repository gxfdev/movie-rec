from common.hive import split_sql, substitute_vars


def test_split_sql_ignores_comments_and_strings():
    sql = """
    -- a ; b
    SELECT 'x;y', "z;w" FROM t; /* c;d */
    SELECT 2;
    """
    parts = split_sql(sql)
    assert len(parts) == 2
    assert "'x;y'" in parts[0]
    assert "SELECT 2" in parts[1]


def test_substitute_vars():
    sql = "SELECT '${dt}', '${hivevar:dt}'"
    assert substitute_vars(sql, {"dt": "2026-11-28"}) == "SELECT '2026-11-28', '2026-11-28'"
