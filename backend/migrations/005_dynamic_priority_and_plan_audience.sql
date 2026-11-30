-- ============================================================================
-- VELOPASS PROTOTYPE 2 UPGRADE (Migration 005)
-- 1. Dynamic `priority_categories` table managed by Admin (seeded with ONLY `STUDENT` & `STAFF`).
-- 2. Removes hardcoded `priority_type` CHECK constraints on `users` & `priority_requests` so Admin
--    can create custom priority categories freely.
-- 3. Adds `audience_mode` ('ALL', 'STANDARD_ONLY', 'PRIORITY_ONLY') & `target_priority_types` (JSON list)
--    to `pass_plans` to enforce exact mutual hiding between Normal, STUDENT (HSSV), and STAFF users.
-- ============================================================================

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS priority_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    user_selectable INTEGER NOT NULL DEFAULT 1 CHECK (user_selectable IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT OR IGNORE INTO priority_categories (code, name, description, is_active, user_selectable, created_at, updated_at)
VALUES
    ('STUDENT', 'Học sinh / Sinh viên (HSSV)', 'Dành cho Học sinh, Sinh viên có thẻ HSSV hoặc ảnh chụp Portal trường học.', 1, 1, '2026-11-30T00:00:00Z', '2026-11-30T00:00:00Z'),
    ('STAFF', 'Cán bộ / Nhân viên (STAFF)', 'Dành cho Cán bộ, Nhân viên nội bộ có thẻ nhân viên hoặc xác nhận đơn vị.', 1, 1, '2026-11-30T00:00:00Z', '2026-11-30T00:00:00Z');

-- Replace fixed-CHECK `priority_type` column on `users` with unconstrained `priority_type`
ALTER TABLE users RENAME COLUMN priority_type TO _legacy_priority_type;
ALTER TABLE users ADD COLUMN priority_type TEXT NOT NULL DEFAULT 'NONE';

UPDATE users
SET priority_type = CASE
        WHEN _legacy_priority_type IN ('STUDENT', 'STAFF') THEN _legacy_priority_type
        ELSE 'NONE'
    END,
    priority_status = CASE
        WHEN _legacy_priority_type IN ('STUDENT', 'STAFF') THEN priority_status
        ELSE 'NONE'
    END,
    _legacy_priority_type = 'NONE';

CREATE INDEX IF NOT EXISTS idx_users_priority_type ON users(priority_type, priority_status);

-- Rebuild `priority_requests` without hardcoded `priority_type` CHECK so custom categories work seamlessly
CREATE TABLE priority_requests_v2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    priority_type TEXT NOT NULL,
    id_card_code TEXT NOT NULL,
    organization_name TEXT NOT NULL,
    proof_note TEXT NOT NULL DEFAULT '',
    proof_image_data TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'APPROVED', 'REJECTED')
    ),
    admin_note TEXT NOT NULL DEFAULT '',
    reviewed_by_admin_id INTEGER DEFAULT NULL REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    reviewed_at TEXT DEFAULT NULL,
    updated_at TEXT NOT NULL
);

INSERT INTO priority_requests_v2 (
    id, user_id, priority_type, id_card_code, organization_name, proof_note,
    proof_image_data, status, admin_note, reviewed_by_admin_id, created_at, reviewed_at, updated_at
)
SELECT
    id, user_id, priority_type, id_card_code, organization_name, proof_note,
    proof_image_data, status, admin_note, reviewed_by_admin_id, created_at, reviewed_at, updated_at
FROM priority_requests;

DROP TABLE priority_requests;
ALTER TABLE priority_requests_v2 RENAME TO priority_requests;

CREATE INDEX IF NOT EXISTS idx_priority_req_status ON priority_requests(status, id DESC);
CREATE INDEX IF NOT EXISTS idx_priority_req_user ON priority_requests(user_id, id DESC);

-- Add granular audience targeting to `pass_plans`
ALTER TABLE pass_plans ADD COLUMN audience_mode TEXT NOT NULL DEFAULT 'ALL' CHECK (
    audience_mode IN ('ALL', 'STANDARD_ONLY', 'PRIORITY_ONLY')
);
ALTER TABLE pass_plans ADD COLUMN target_priority_types TEXT NOT NULL DEFAULT '[]';

-- 1. Hide `Vé Tháng Tiêu Chuẩn` from users who already hold an APPROVED priority status
UPDATE pass_plans
SET audience_mode = 'STANDARD_ONLY',
    requires_priority = 0,
    target_priority_types = '[]'
WHERE code = 'MONTHLY_STANDARD';

-- 2. Restrict `Vé Tháng Ưu Đãi HSSV` strictly to `STUDENT` (hidden from Normal & STAFF)
UPDATE pass_plans
SET audience_mode = 'PRIORITY_ONLY',
    requires_priority = 1,
    target_priority_types = '["STUDENT"]'
WHERE code = 'MONTHLY_STUDENT';

-- 3. Restrict `Vé Năm Tiêu Chuẩn STAFF (365 Ngày)` strictly to `STAFF` (hidden from Normal & HSSV)
UPDATE pass_plans
SET audience_mode = 'PRIORITY_ONLY',
    requires_priority = 1,
    target_priority_types = '["STAFF"]'
WHERE code = 'STAFF_UNLIMITED' OR UPPER(code) LIKE '%STAFF%' OR UPPER(name) LIKE '%STAFF%';

-- 4. Any other pre-existing `requires_priority = 1` plan defaults to `PRIORITY_ONLY`
UPDATE pass_plans
SET audience_mode = 'PRIORITY_ONLY'
WHERE requires_priority = 1 AND audience_mode = 'ALL';
