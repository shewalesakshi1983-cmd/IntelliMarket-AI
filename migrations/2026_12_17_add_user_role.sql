-- Apply once to an existing IntelliMarket AI MySQL database before deploying
-- the Admin module. Existing accounts remain regular users by default.
ALTER TABLE users
  ADD COLUMN role VARCHAR(16) NOT NULL DEFAULT 'user';

-- Remove legacy dataset labels and user-entered cleaning values from audit rows.
UPDATE activity_logs
SET details_json = JSON_REMOVE(
  details_json,
  '$.source_dataset_name',
  '$.cleaned_dataset_name',
  '$.cleaning_options'
)
WHERE action = 'dataset.cleaned' AND details_json IS NOT NULL;

-- Initial admin bootstrap is deliberately an operator action, never registration.
-- After applying the schema, promote one trusted account with:
-- UPDATE users SET role = 'admin' WHERE email = 'trusted-admin@example.com';
