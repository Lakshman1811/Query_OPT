"""
Creates a small e-commerce style schema (customers, products, orders) in
Postgres and fills it with synthetic data using Faker.

The schema is INTENTIONALLY under-indexed on purpose:
  - orders.customer_id has no index
  - orders.order_date has no index
This gives the optimizer agent something real to find and fix.

Run:
    python seed_data.py
"""

import os
import random
from datetime import datetime, timedelta

import psycopg2
from faker import Faker
from dotenv import load_dotenv

load_dotenv()

PG_CONFIG = dict(
    host=os.getenv("PG_HOST", "localhost"),
    port=os.getenv("PG_PORT", "5432"),
    dbname=os.getenv("PG_DB", "optimizer_db"),
    user=os.getenv("PG_USER", "optimizer"),
    password=os.getenv("PG_PASSWORD", "optimizer"),
)

SEED = 42  # fixed seed so every run produces the same data and the same plans

N_CUSTOMERS = 2_000
N_PRODUCTS = 500
N_ORDERS = 50_000

SCHEMA_SQL = """
DROP TABLE IF EXISTS order_items CASCADE;
DROP TABLE IF EXISTS orders CASCADE;
DROP TABLE IF EXISTS products CASCADE;
DROP TABLE IF EXISTS customers CASCADE;

CREATE TABLE customers (
    customer_id SERIAL PRIMARY KEY,
    full_name   TEXT NOT NULL,
    email       TEXT NOT NULL,
    city        TEXT NOT NULL,
    country     TEXT NOT NULL,
    signup_date DATE NOT NULL
);

CREATE TABLE products (
    product_id  SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    price       NUMERIC(10, 2) NOT NULL
);

-- No index on customer_id or order_date on purpose.
CREATE TABLE orders (
    order_id    SERIAL PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    order_date  DATE NOT NULL,
    status      TEXT NOT NULL
);

CREATE TABLE order_items (
    order_item_id SERIAL PRIMARY KEY,
    order_id      INTEGER NOT NULL REFERENCES orders(order_id),
    product_id    INTEGER NOT NULL REFERENCES products(product_id),
    quantity      INTEGER NOT NULL
);
"""


def seed():
    random.seed(SEED)
    Faker.seed(SEED)
    fake = Faker()
    conn = psycopg2.connect(**PG_CONFIG)
    cur = conn.cursor()

    print("Creating schema...")
    cur.execute(SCHEMA_SQL)
    conn.commit()

    print(f"Inserting {N_CUSTOMERS} customers...")
    customer_rows = [
        (
            fake.name(),
            fake.email(),
            fake.city(),
            fake.country(),
            fake.date_between(start_date="-3y", end_date="-1y"),
        )
        for _ in range(N_CUSTOMERS)
    ]
    cur.executemany(
        "INSERT INTO customers (full_name, email, city, country, signup_date) "
        "VALUES (%s, %s, %s, %s, %s)",
        customer_rows,
    )
    conn.commit()

    print(f"Inserting {N_PRODUCTS} products...")
    categories = ["Electronics", "Books", "Clothing", "Home", "Sports", "Toys"]
    product_rows = [
        (fake.word().title(), random.choice(categories), round(random.uniform(5, 500), 2))
        for _ in range(N_PRODUCTS)
    ]
    cur.executemany(
        "INSERT INTO products (name, category, price) VALUES (%s, %s, %s)",
        product_rows,
    )
    conn.commit()

    print(f"Inserting {N_ORDERS} orders (this may take a moment)...")
    statuses = ["placed", "shipped", "delivered", "cancelled"]
    start = datetime(2023, 1, 1)
    order_rows = [
        (
            random.randint(1, N_CUSTOMERS),
            (start + timedelta(days=random.randint(0, 600))).date(),
            random.choice(statuses),
        )
        for _ in range(N_ORDERS)
    ]
    cur.executemany(
        "INSERT INTO orders (customer_id, order_date, status) VALUES (%s, %s, %s)",
        order_rows,
    )
    conn.commit()

    print("Inserting order_items...")
    cur.execute("SELECT order_id FROM orders")
    order_ids = [r[0] for r in cur.fetchall()]
    item_rows = []
    for oid in order_ids:
        for _ in range(random.randint(1, 3)):
            item_rows.append((oid, random.randint(1, N_PRODUCTS), random.randint(1, 5)))
    cur.executemany(
        "INSERT INTO order_items (order_id, product_id, quantity) VALUES (%s, %s, %s)",
        item_rows,
    )
    conn.commit()

    print("Refreshing planner statistics (ANALYZE)...")
    cur.execute("ANALYZE;")
    conn.commit()

    cur.close()
    conn.close()
    print("Done. Database seeded with realistic, deliberately under-indexed data.")


if __name__ == "__main__":
    seed()
