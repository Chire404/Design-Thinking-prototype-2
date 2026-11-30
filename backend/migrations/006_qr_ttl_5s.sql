-- Prototype 2.11: Relax system_settings.qr_ttl_seconds CHECK constraint to 5..600s and set QR auto-reset to 5s
PRAGMA foreign_keys = OFF;

CREATE TABLE system_settings_new (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    fare_amount INTEGER NOT NULL DEFAULT 4000 CHECK (fare_amount > 0),
    qr_ttl_seconds INTEGER NOT NULL DEFAULT 5 CHECK (qr_ttl_seconds BETWEEN 5 AND 600),
    low_balance_threshold INTEGER NOT NULL DEFAULT 20000 CHECK (low_balance_threshold >= 0),
    topup_min_amount INTEGER NOT NULL DEFAULT 4000 CHECK (topup_min_amount >= 1000),
    topup_max_amount INTEGER NOT NULL DEFAULT 10000000 CHECK (topup_max_amount >= topup_min_amount),
    topup_expiry_minutes INTEGER NOT NULL DEFAULT 30 CHECK (topup_expiry_minutes BETWEEN 5 AND 1440),
    notifications_enabled INTEGER NOT NULL DEFAULT 1 CHECK (notifications_enabled IN (0, 1)),
    updated_by_admin_id INTEGER DEFAULT NULL REFERENCES users(id) ON DELETE SET NULL,
    updated_at TEXT NOT NULL
);

INSERT INTO system_settings_new (
    id, fare_amount, qr_ttl_seconds, low_balance_threshold,
    topup_min_amount, topup_max_amount, topup_expiry_minutes,
    notifications_enabled, updated_by_admin_id, updated_at
)
SELECT
    id, fare_amount, 5, low_balance_threshold,
    topup_min_amount, topup_max_amount, topup_expiry_minutes,
    notifications_enabled, updated_by_admin_id, updated_at
FROM system_settings;

DROP TABLE system_settings;
ALTER TABLE system_settings_new RENAME TO system_settings;

PRAGMA foreign_keys = ON;
