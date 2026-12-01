import sqlite3

from dm.app.pages import reports_page


def test_sales_fulfillment_aggregates_repeated_order_and_delivery_lines():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        """
        CREATE TABLE sales_order (so_id TEXT, material_id TEXT, qty INTEGER);
        CREATE TABLE delivery_note (so_id TEXT, material_id TEXT, qty INTEGER);
        INSERT INTO sales_order VALUES
          ('SO-1', 'M-1', 5),
          ('SO-1', 'M-1', 7),
          ('SO-1', 'M-2', 4),
          ('SO-2', 'M-1', 9);
        INSERT INTO delivery_note VALUES
          ('SO-1', 'M-1', 3),
          ('SO-1', 'M-1', 2),
          ('SO-2', 'M-1', 1);
        """
    )
    try:
        rows = connection.execute(reports_page._SALES_FULFILLMENT_SQL).fetchall()
    finally:
        connection.close()

    assert rows == [
        ("SO-1", "M-1", 12, 5, 7),
        ("SO-1", "M-2", 4, 0, 4),
        ("SO-2", "M-1", 9, 1, 8),
    ]
