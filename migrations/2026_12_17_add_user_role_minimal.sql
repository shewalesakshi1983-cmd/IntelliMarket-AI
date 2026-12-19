-- Additive, non-destructive fix for a MySQL users table that predates the role column.
-- Apply once to an existing schema where users.role is absent.
-- Existing rows receive the default 'user'; no rows are deleted, truncated, or reset.
-- Do not also apply 2026_12_17_add_user_role.sql, which contains this same ALTER plus
-- a separate legacy activity_logs cleanup and would fail on the duplicate column.
ALTER TABLE users
  ADD COLUMN role VARCHAR(16) NOT NULL DEFAULT 'user';