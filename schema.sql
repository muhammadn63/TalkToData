DROP TABLE IF EXISTS sales;
DROP TABLE IF EXISTS products;

CREATE TABLE products (
    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price REAL NOT NULL
);

CREATE TABLE sales (
    sale_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER,
    quantity INTEGER NOT NULL,
    sale_date TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products (product_id)
);

INSERT INTO products (name, category, price) VALUES 
('Wireless Mouse', 'Electronics', 25.00),
('Mechanical Keyboard', 'Electronics', 80.00),
('Coffee Mug', 'Kitchen', 15.00),
('Running Shoes', 'Apparel', 120.00),
('Desk Lamp', 'Home', 35.00);

INSERT INTO sales (product_id, quantity, sale_date) VALUES 
(1, 3, '2026-06-01'),
(2, 1, '2026-06-02'),
(3, 5, '2026-06-02'),
(4, 2, '2026-06-03'),
(1, 1, '2026-06-04'),
(5, 4, '2026-06-05');