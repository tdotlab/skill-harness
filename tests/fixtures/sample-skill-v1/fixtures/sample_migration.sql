-- Sample migration fixture for safe-migration-reviewer evals
ALTER TABLE orders ADD COLUMN discount_cents INTEGER NOT NULL DEFAULT 0;
CREATE INDEX idx_orders_created_at ON orders(created_at);
