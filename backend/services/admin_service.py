"""Admin Dashboard KPIs, User management, Ledger filtering, Bank/System config, and Audit Logs."""

from __future__ import annotations

import csv
import io
import json
from datetime import timedelta

from backend.database import atomic_transaction, read_db, row_to_dict, rows_to_dicts
from backend.services import AppError
from backend.services.card_wallet_service import (
    PRIORITY_LABELS,
    compute_card_status,
    create_notification_in_tx,
    emit_user_realtime_update,
    get_priority_labels_map,
    get_system_settings_in_tx,
    sync_card_status_in_tx,
)
from backend.services.qr_service import _issue_qr_token_in_tx
from backend.services.topup_service import expire_stale_topups_in_tx
from backend.utils.formatters import format_vnd, generate_tx_code, utc_now, utc_now_iso
from backend.utils.security import validate_positive_vnd_integer


def get_admin_dashboard_metrics(period: str = "day") -> dict:
    """Return all 8 required executive KPIs plus time-series chart data by day/week/month."""
    period = (period or "day").lower()
    now_dt = utc_now()

    with read_db() as conn:
        settings = get_system_settings_in_tx(conn)
        fare = int(settings["fare_amount"])

        total_users = conn.execute("SELECT COUNT(*) AS c FROM users WHERE role = 'USER'").fetchone()["c"]
        active_cards = conn.execute(
            """
            SELECT COUNT(*) AS c
            FROM users u
            JOIN wallets w ON w.user_id = u.id
            WHERE u.role = 'USER' AND u.status = 'ACTIVE' AND w.status = 'ACTIVE'
              AND (
                w.balance >= ?
                OR EXISTS (
                    SELECT 1 FROM user_passes up
                    WHERE up.user_id = u.id AND up.status = 'ACTIVE' AND up.starts_at <= ? AND up.expires_at > ?
                )
              )
            """,
            (fare, utc_now_iso(), utc_now_iso()),
        ).fetchone()["c"]
        active_passes_count = conn.execute(
            "SELECT COUNT(*) AS c FROM user_passes WHERE status = 'ACTIVE' AND expires_at > ?",
            (utc_now_iso(),),
        ).fetchone()["c"]
        auto_approved_topups = conn.execute(
            "SELECT COUNT(*) AS c FROM topup_transactions WHERE status = 'SUCCESS' AND payment_provider = 'AUTO_BANK_RECONCILE'"
        ).fetchone()["c"]
        suspended_cards = conn.execute(
            """
            SELECT COUNT(*) AS c
            FROM users u
            JOIN wallets w ON w.user_id = u.id
            WHERE u.role = 'USER' AND (u.status = 'SUSPENDED' OR w.status = 'LOCKED')
            """
        ).fetchone()["c"]
        insufficient_cards = conn.execute(
            """
            SELECT COUNT(*) AS c
            FROM users u
            JOIN wallets w ON w.user_id = u.id
            WHERE u.role = 'USER' AND u.status = 'ACTIVE' AND w.status = 'ACTIVE' AND w.balance < ?
            """,
            (fare,),
        ).fetchone()["c"]

        total_topup = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS s FROM topup_transactions WHERE status = 'SUCCESS'"
        ).fetchone()["s"]
        total_spent = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS s FROM usage_transactions WHERE status = 'SUCCESS'"
        ).fetchone()["s"]

        success_scans = conn.execute(
            "SELECT COUNT(*) AS c FROM scan_logs WHERE status = 'SUCCESS'"
        ).fetchone()["c"]
        failed_scans = conn.execute(
            "SELECT COUNT(*) AS c FROM scan_logs WHERE status = 'FAILED'"
        ).fetchone()["c"]
        pending_topups = conn.execute(
            "SELECT COUNT(*) AS c FROM topup_transactions WHERE status IN ('PENDING', 'PROCESSING')"
        ).fetchone()["c"]
        open_support = conn.execute(
            "SELECT COUNT(*) AS c FROM support_requests WHERE status != 'RESOLVED'"
        ).fetchone()["c"]

        # Build chart buckets
        if period == "month":
            days_back = 180
            group_expr = "substr(created_at, 1, 7)"  # YYYY-MM
            buckets = []
            y, m = now_dt.year, now_dt.month
            for i in range(5, -1, -1):
                mm = m - i
                yy = y
                while mm <= 0:
                    mm += 12
                    yy -= 1
                buckets.append(f"{yy:04d}-{mm:02d}")
        elif period == "week":
            days_back = 56
            group_expr = "strftime('%Y-W%W', substr(created_at, 1, 19))"
            buckets = []
            for i in range(7, -1, -1):
                d = now_dt - timedelta(days=i * 7)
                buckets.append(d.strftime("%Y-W%W"))
        else:
            days_back = 7
            group_expr = "substr(created_at, 1, 10)"  # YYYY-MM-DD
            buckets = [(now_dt - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(6, -1, -1)]

        cutoff_iso = (now_dt - timedelta(days=days_back + 7)).strftime("%Y-%m-%dT00:00:00Z")

        topup_series = {
            r["bucket"]: int(r["total"])
            for r in conn.execute(
                f"""
                SELECT {group_expr} AS bucket, COALESCE(SUM(amount), 0) AS total
                FROM topup_transactions
                WHERE status = 'SUCCESS' AND created_at >= ?
                GROUP BY bucket
                """,
                (cutoff_iso,),
            ).fetchall()
        }
        usage_series = {
            r["bucket"]: {"revenue": int(r["total"]), "count": int(r["cnt"])}
            for r in conn.execute(
                f"""
                SELECT {group_expr} AS bucket, COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt
                FROM usage_transactions
                WHERE status = 'SUCCESS' AND created_at >= ?
                GROUP BY bucket
                """,
                (cutoff_iso,),
            ).fetchall()
        }

        chart = [
            {
                "label": b,
                "topup_amount": topup_series.get(b, 0),
                "usage_amount": usage_series.get(b, {}).get("revenue", 0),
                "scan_count": usage_series.get(b, {}).get("count", 0),
            }
            for b in buckets
        ]

        recent_scans = rows_to_dicts(
            conn.execute(
                """
                SELECT sl.*, u.full_name AS user_name, a.full_name AS admin_name
                FROM scan_logs sl
                LEFT JOIN users u ON u.id = sl.user_id
                LEFT JOIN users a ON a.id = sl.admin_id
                ORDER BY sl.id DESC LIMIT 15
                """
            ).fetchall()
        )
        for s in recent_scans:
            s["amount_formatted"] = f"-{format_vnd(s['amount'])}" if s["amount"] else "0 VNĐ"
            s["balance_before_formatted"] = (
                format_vnd(s["balance_before"]) if s["balance_before"] is not None else "—"
            )
            s["balance_after_formatted"] = (
                format_vnd(s["balance_after"]) if s["balance_after"] is not None else "—"
            )

    return {
        "kpis": {
            "total_users": int(total_users),
            "active_cards": int(active_cards),
            "suspended_cards": int(suspended_cards),
            "insufficient_cards": int(insufficient_cards),
            "total_topup": int(total_topup),
            "total_topup_formatted": format_vnd(total_topup),
            "total_spent": int(total_spent),
            "total_spent_formatted": format_vnd(total_spent),
            "success_scans": int(success_scans),
            "failed_scans": int(failed_scans),
            "pending_topups": int(pending_topups),
            "open_support": int(open_support),
            "active_passes": int(active_passes_count),
            "auto_approved_topups": int(auto_approved_topups),
        },
        "period": period,
        "chart": chart,
        "recent_scans": recent_scans,
    }


def list_users_for_admin(search: str = "", status_filter: str = "") -> list[dict]:
    search = (search or "").strip()
    status_filter = (status_filter or "").strip().upper()
    now_iso = utc_now_iso()

    with read_db() as conn:
        settings = get_system_settings_in_tx(conn)
        fare = int(settings["fare_amount"])

        sql = """
            SELECT u.id, u.username, u.full_name, u.email, u.phone, u.vehicle_plate,
                   u.priority_type, u.priority_status, u.priority_card_code, u.priority_org,
                   u.role, u.status, u.created_at,
                   w.balance, w.total_topup, w.total_spent, w.status AS wallet_status,
                   vc.id AS card_id, vc.card_number, vc.issued_at,
                   EXISTS(
                       SELECT 1 FROM qr_tokens qt
                       WHERE qt.card_id = vc.id AND qt.status = 'ACTIVE' AND qt.expires_at > ?
                   ) AS has_live_qr_token,
                   EXISTS(
                       SELECT 1 FROM user_passes up
                       WHERE up.user_id = u.id AND up.status = 'ACTIVE' AND up.starts_at <= ? AND up.expires_at > ?
                   ) AS has_active_pass
            FROM users u
            JOIN wallets w ON w.user_id = u.id
            JOIN virtual_cards vc ON vc.user_id = u.id
            WHERE u.role = 'USER'
        """
        params: list = [now_iso, now_iso, now_iso]

        if search:
            like = f"%{search}%"
            sql += " AND (u.username LIKE ? OR u.full_name LIKE ? OR u.email LIKE ? OR vc.card_number LIKE ? OR u.vehicle_plate LIKE ?)"
            params.extend([like, like, like, like, like])

        if status_filter in ("ACTIVE", "SUSPENDED", "PENDING"):
            sql += " AND u.status = ?"
            params.append(status_filter)

        sql += " ORDER BY u.id DESC LIMIT 5000"
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
        labels_map = get_priority_labels_map(conn)

    for r in rows:
        eff_status = "SUSPENDED" if r["wallet_status"] == "LOCKED" else r["status"]
        r["has_active_pass"] = bool(r["has_active_pass"])
        p_code = (r.get("priority_type") or "NONE").upper()
        r["priority_label"] = labels_map.get(p_code, p_code if p_code != "NONE" else "Phổ thông")
        r["card_status"] = compute_card_status(
            eff_status, int(r["balance"]), fare, has_active_pass=r["has_active_pass"]
        )
        r["qr_enabled"] = r["card_status"] == "ACTIVE"
        r["balance_formatted"] = format_vnd(r["balance"])
        r["total_topup_formatted"] = format_vnd(r["total_topup"])
        r["total_spent_formatted"] = format_vnd(r["total_spent"])
    return rows


def get_admin_user_detail(target_user_id: int) -> dict:
    now_iso = utc_now_iso()
    with read_db() as conn:
        settings = get_system_settings_in_tx(conn)
        fare = int(settings["fare_amount"])

        user = row_to_dict(
            conn.execute(
                """
                SELECT id, username, full_name, email, phone, vehicle_plate,
                       priority_type, priority_status, priority_card_code, priority_org, priority_expires_at,
                       role, status, created_at, updated_at
                FROM users WHERE id = ?
                """,
                (target_user_id,),
            ).fetchone()
        )
        if not user:
            raise AppError("USER_NOT_FOUND", "Không tìm thấy người dùng.", 404)
        labels_map = get_priority_labels_map(conn)
        p_code = (user.get("priority_type") or "NONE").upper()
        user["priority_label"] = labels_map.get(p_code, p_code if p_code != "NONE" else "Phổ thông")

        wallet = row_to_dict(conn.execute("SELECT * FROM wallets WHERE user_id = ?", (target_user_id,)).fetchone())
        card = row_to_dict(conn.execute("SELECT * FROM virtual_cards WHERE user_id = ?", (target_user_id,)).fetchone())
        active_qr = row_to_dict(
            conn.execute(
                "SELECT id, expires_at, created_at FROM qr_tokens WHERE card_id = ? AND status = 'ACTIVE' AND expires_at > ?",
                (card["id"], now_iso),
            ).fetchone()
        )

        passes = rows_to_dicts(
            conn.execute(
                "SELECT * FROM user_passes WHERE user_id = ? ORDER BY id DESC LIMIT 15",
                (target_user_id,),
            ).fetchall()
        )
        has_active_pass = any(
            p["status"] == "ACTIVE" and p["starts_at"] <= now_iso < p["expires_at"] for p in passes
        )

        eff_status = "SUSPENDED" if wallet["status"] == "LOCKED" else user["status"]
        card["status"] = compute_card_status(
            eff_status, int(wallet["balance"]), fare, has_active_pass=has_active_pass
        )
        card["qr_enabled"] = card["status"] == "ACTIVE"
        card["has_active_pass"] = has_active_pass
        card["active_qr_token"] = active_qr

        wallet["balance_formatted"] = format_vnd(wallet["balance"])
        wallet["total_topup_formatted"] = format_vnd(wallet["total_topup"])
        wallet["total_spent_formatted"] = format_vnd(wallet["total_spent"])

        topups = rows_to_dicts(
            conn.execute(
                "SELECT * FROM topup_transactions WHERE user_id = ? ORDER BY id DESC LIMIT 30",
                (target_user_id,),
            ).fetchall()
        )
        for t in topups:
            t["amount_formatted"] = format_vnd(t["amount"])

        usages = rows_to_dicts(
            conn.execute(
                """
                SELECT ut.*, a.full_name AS admin_name
                FROM usage_transactions ut
                LEFT JOIN users a ON a.id = ut.admin_id
                WHERE ut.user_id = ?
                ORDER BY ut.id DESC LIMIT 30
                """,
                (target_user_id,),
            ).fetchall()
        )
        for u in usages:
            u["amount_formatted"] = (
                "0 VNĐ (Vé Tháng)" if u.get("payment_method") == "MONTHLY_PASS" else f"-{format_vnd(u['amount'])}"
            )
            u["balance_before_formatted"] = format_vnd(u["balance_before"])
            u["balance_after_formatted"] = format_vnd(u["balance_after"])

        support_tickets = rows_to_dicts(
            conn.execute(
                "SELECT * FROM support_requests WHERE user_id = ? ORDER BY id DESC LIMIT 20",
                (target_user_id,),
            ).fetchall()
        )

    return {
        "user": user,
        "wallet": wallet,
        "card": card,
        "passes": passes,
        "topups": topups,
        "usages": usages,
        "support_requests": support_tickets,
    }


def set_user_account_status(
    admin_id: int,
    target_user_id: int,
    suspend: bool,
    reason: str,
    qr_hmac_secret: str,
    ip_address: str = "",
) -> dict:
    """Suspend or Activate a User account, revoke/reactivate QR, and write immutable Audit Log."""
    new_status = "SUSPENDED" if suspend else "ACTIVE"
    action_name = "SUSPEND_USER" if suspend else "ACTIVATE_USER"
    reason = (reason or ("Khóa theo quyết định quản trị" if suspend else "Mở khóa tài khoản")).strip()[:250]
    now_iso = utc_now_iso()
    post_events: list[tuple[int, str, dict]] = []

    with atomic_transaction() as conn:
        target = conn.execute("SELECT id, username, role, status FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if not target:
            raise AppError("USER_NOT_FOUND", "Không tìm thấy người dùng.", 404)
        if target["role"] != "USER":
            raise AppError("FORBIDDEN_TARGET", "Không thể khóa tài khoản Quản trị viên tại mục này.", 403)

        conn.execute(
            "UPDATE users SET status = ?, updated_at = ? WHERE id = ?",
            (new_status, now_iso, target_user_id),
        )
        conn.execute(
            "UPDATE virtual_cards SET card_version = card_version + 1, updated_at = ? WHERE user_id = ?",
            (now_iso, target_user_id),
        )
        card = sync_card_status_in_tx(conn, target_user_id)
        settings = get_system_settings_in_tx(conn)

        next_qr = None
        if not suspend and card["status"] == "ACTIVE":
            next_qr = _issue_qr_token_in_tx(
                conn=conn,
                user_id=target_user_id,
                card_id=int(card["id"]),
                card_version=int(card["card_version"]),
                ttl_seconds=int(settings["qr_ttl_seconds"]),
                qr_hmac_secret=qr_hmac_secret,
            )

        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, ?, 'USER', ?, ?, ?, ?)
            """,
            (
                admin_id,
                action_name,
                str(target_user_id),
                json.dumps(
                    {
                        "username": target["username"],
                        "previous_status": target["status"],
                        "new_status": new_status,
                        "reason": reason,
                    },
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )

        notif = create_notification_in_tx(
            conn,
            user_id=target_user_id,
            notif_type="ACCOUNT_SUSPENDED" if suspend else "ACCOUNT_ACTIVATED",
            title="Tài khoản đã bị tạm khóa" if suspend else "Tài khoản đã được mở khóa",
            message=(
                f"Tài khoản của bạn đã bị tạm khóa: {reason}"
                if suspend
                else f"Tài khoản và thẻ điện tử của bạn đã hoạt động trở lại ({reason})."
            ),
            metadata={"status": new_status, "reason": reason},
        )
        if notif:
            post_events.append((target_user_id, "notification", notif))

        post_events.append(
            (
                target_user_id,
                "account_status_changed",
                {
                    "user_status": new_status,
                    "card_status": card["status"],
                    "next_qr": next_qr,
                    "reason": reason,
                },
            )
        )

    for uid, ev, data in post_events:
        emit_user_realtime_update(uid, ev, data)

    return {"user_id": target_user_id, "status": new_status, "card_status": card["status"]}


def admin_adjust_wallet_balance(
    admin_id: int,
    target_user_id: int,
    direction: str,
    raw_amount,
    reason: str,
    qr_hmac_secret: str,
    ip_address: str = "",
) -> dict:
    """Create an explicit Wallet Ledger adjustment entry with mandatory reason & AuditLog (Section 14.2)."""
    direction = (direction or "").upper()
    if direction not in ("CREDIT", "DEBIT"):
        raise AppError("INVALID_DIRECTION", "Loại điều chỉnh phải là CREDIT hoặc DEBIT.", 400)
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise AppError("REASON_REQUIRED", "Bắt buộc nhập lý do điều chỉnh số dư tối thiểu 5 ký tự.", 400)

    try:
        amount = validate_positive_vnd_integer(raw_amount, "Số tiền điều chỉnh")
    except ValueError as exc:
        raise AppError("INVALID_AMOUNT", str(exc), 400) from exc

    now_iso = utc_now_iso()
    post_events: list[tuple[int, str, dict]] = []

    with atomic_transaction() as conn:
        wallet = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (target_user_id,)).fetchone()
        if not wallet:
            raise AppError("USER_NOT_FOUND", "Không tìm thấy ví người dùng.", 404)

        balance_before = int(wallet["balance"])
        if direction == "DEBIT" and balance_before < amount:
            raise AppError("INSUFFICIENT_BALANCE", "Không thể điều chỉnh giảm vượt quá số dư hiện tại (số dư không được âm).", 400)

        balance_after = balance_before + amount if direction == "CREDIT" else balance_before - amount
        tx_type = "ADJUSTMENT_CREDIT" if direction == "CREDIT" else "ADJUSTMENT_DEBIT"
        tx_code = generate_tx_code("ADJ")

        if direction == "CREDIT":
            conn.execute(
                "UPDATE wallets SET balance = balance + ?, updated_at = ? WHERE id = ?",
                (amount, now_iso, wallet["id"]),
            )
        else:
            cur = conn.execute(
                "UPDATE wallets SET balance = balance - ?, updated_at = ? WHERE id = ? AND balance >= ?",
                (amount, now_iso, wallet["id"], amount),
            )
            if cur.rowcount != 1:
                raise AppError("INSUFFICIENT_BALANCE", "Số dư không đủ.", 400)

        conn.execute(
            """
            INSERT INTO wallet_transactions (
                transaction_code, user_id, wallet_id, transaction_type, approval_mode,
                amount, balance_before, balance_after, reference_type, reference_id,
                admin_id, description, created_at
            ) VALUES (?, ?, ?, ?, 'MANUAL', ?, ?, ?, 'ADMIN_ADJUSTMENT', ?, ?, ?, ?)
            """,
            (
                tx_code,
                target_user_id,
                wallet["id"],
                tx_type,
                amount,
                balance_before,
                balance_after,
                tx_code,
                admin_id,
                f"Điều chỉnh số dư [THỦ CÔNG] bởi Admin: {reason}",
                now_iso,
            ),
        )

        settings = get_system_settings_in_tx(conn)
        card = sync_card_status_in_tx(conn, target_user_id)
        next_qr = None
        if card["status"] == "ACTIVE":
            next_qr = _issue_qr_token_in_tx(
                conn=conn,
                user_id=target_user_id,
                card_id=int(card["id"]),
                card_version=int(card["card_version"]),
                ttl_seconds=int(settings["qr_ttl_seconds"]),
                qr_hmac_secret=qr_hmac_secret,
            )

        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, 'ADJUST_WALLET_BALANCE', 'WALLET', ?, ?, ?, ?)
            """,
            (
                admin_id,
                str(wallet["id"]),
                json.dumps(
                    {
                        "transaction_code": tx_code,
                        "user_id": target_user_id,
                        "direction": direction,
                        "amount": amount,
                        "balance_before": balance_before,
                        "balance_after": balance_after,
                        "reason": reason,
                    },
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )

        post_events.append(
            (
                target_user_id,
                "topup_confirmed",
                {
                    "transaction_code": tx_code,
                    "amount": amount,
                    "balance_before": balance_before,
                    "balance_after": balance_after,
                    "balance_formatted": format_vnd(balance_after),
                    "card_status": card["status"],
                    "next_qr": next_qr,
                },
            )
        )

    for uid, ev, data in post_events:
        emit_user_realtime_update(uid, ev, data)

    return {
        "transaction_code": tx_code,
        "balance_before": balance_before,
        "balance_after": balance_after,
        "balance_after_formatted": format_vnd(balance_after),
        "card_status": card["status"],
    }


def list_admin_transactions(
    tx_type: str = "",
    approval_mode: str = "",
    user_query: str = "",
    date_from: str = "",
    date_to: str = "",
    min_amount: str = "",
    max_amount: str = "",
    limit: int = 250,
) -> list[dict]:
    """Filterable Wallet Ledger with explicit TỰ ĐỘNG / THỦ CÔNG approval badges."""
    sql = """
        SELECT wt.*, u.username, u.full_name AS user_name, a.full_name AS admin_name
        FROM wallet_transactions wt
        JOIN users u ON u.id = wt.user_id
        LEFT JOIN users a ON a.id = wt.admin_id
        WHERE 1 = 1
    """
    params: list = []

    if tx_type:
        sql += " AND wt.transaction_type = ?"
        params.append(tx_type.upper())
    if approval_mode and approval_mode.upper() in ("AUTO", "MANUAL"):
        sql += " AND wt.approval_mode = ?"
        params.append(approval_mode.upper())
    if user_query:
        like = f"%{user_query.strip()}%"
        sql += " AND (u.username LIKE ? OR u.full_name LIKE ? OR u.email LIKE ? OR wt.transaction_code LIKE ?)"
        params.extend([like, like, like, like])
    if date_from:
        sql += " AND wt.created_at >= ?"
        params.append(f"{date_from.strip()}T00:00:00Z")
    if date_to:
        sql += " AND wt.created_at <= ?"
        params.append(f"{date_to.strip()}T23:59:59.999999Z")
    if min_amount and str(min_amount).isdigit():
        sql += " AND wt.amount >= ?"
        params.append(int(min_amount))
    if max_amount and str(max_amount).isdigit():
        sql += " AND wt.amount <= ?"
        params.append(int(max_amount))

    safe_limit = min(max(1, int(limit)), 50000)
    sql += " ORDER BY wt.id DESC LIMIT ?"
    params.append(safe_limit)

    with read_db() as conn:
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())

    for r in rows:
        is_debit = r["transaction_type"] in ("USAGE", "PASS_PURCHASE", "ADJUSTMENT_DEBIT")
        r["signed_amount_formatted"] = f"{'-' if is_debit else '+'}{format_vnd(r['amount'])}"
        r["amount_formatted"] = format_vnd(r["amount"])
        r["balance_before_formatted"] = format_vnd(r["balance_before"])
        r["balance_after_formatted"] = format_vnd(r["balance_after"])
        mode = (r.get("approval_mode") or ("MANUAL" if r.get("admin_id") and r["transaction_type"] in ("TOPUP", "ADJUSTMENT_CREDIT", "ADJUSTMENT_DEBIT") else "AUTO")).upper()
        r["approval_mode"] = mode
        r["approval_badge_text"] = "THỦ CÔNG" if mode == "MANUAL" else "TỰ ĐỘNG"
        r["status"] = "SUCCESS"
    return rows


def list_admin_scan_logs(
    status_filter: str = "",
    scan_type: str = "",
    user_query: str = "",
    date_from: str = "",
    date_to: str = "",
    limit: int = 300,
) -> dict:
    """Comprehensive Gate Scan Logs query (includes Wallet deductions, 0 VND Monthly Pass trips & FAILED scans)."""
    status_clean = (status_filter or "").strip().upper()
    type_clean = (scan_type or "").strip().upper()
    query_clean = (user_query or "").strip()

    sql = """
        SELECT sl.*,
               u.full_name AS user_name,
               u.username,
               u.vehicle_plate,
               u.priority_type,
               u.priority_status,
               a.full_name AS admin_name,
               ut.transaction_code AS usage_tx_code,
               ut.payment_method AS usage_payment_method,
               up.pass_code AS pass_code,
               up.plan_name AS pass_plan_name
        FROM scan_logs sl
        LEFT JOIN users u ON u.id = sl.user_id
        LEFT JOIN users a ON a.id = sl.admin_id
        LEFT JOIN usage_transactions ut ON ut.id = sl.usage_transaction_id
        LEFT JOIN user_passes up ON up.id = ut.pass_id
        WHERE 1 = 1
    """
    params: list = []

    if status_clean in ("SUCCESS", "FAILED"):
        sql += " AND sl.status = ?"
        params.append(status_clean)

    if type_clean == "MONTHLY_PASS":
        sql += " AND sl.status = 'SUCCESS' AND (ut.payment_method = 'MONTHLY_PASS' OR (sl.amount = 0 AND sl.message LIKE '%Vé Tháng%'))"
    elif type_clean == "WALLET":
        sql += " AND sl.status = 'SUCCESS' AND COALESCE(ut.payment_method, 'WALLET') = 'WALLET' AND sl.amount > 0"
    elif type_clean == "FAILED":
        sql += " AND sl.status = 'FAILED'"
    elif type_clean:
        sql += " AND sl.status = 'FAILED' AND sl.error_code = ?"
        params.append(type_clean)

    if query_clean:
        like = f"%{query_clean}%"
        sql += """
            AND (
                u.full_name LIKE ?
                OR u.username LIKE ?
                OR sl.card_number LIKE ?
                OR u.vehicle_plate LIKE ?
                OR ut.transaction_code LIKE ?
                OR up.pass_code LIKE ?
                OR sl.error_code LIKE ?
                OR sl.message LIKE ?
            )
        """
        params.extend([like, like, like, like, like, like, like, like])

    if date_from:
        sql += " AND sl.created_at >= ?"
        params.append(f"{date_from.strip()}T00:00:00Z")
    if date_to:
        sql += " AND sl.created_at <= ?"
        params.append(f"{date_to.strip()}T23:59:59.999999Z")

    safe_limit = min(max(1, int(limit)), 50000)
    sql += " ORDER BY sl.id DESC LIMIT ?"
    params.append(safe_limit)

    with read_db() as conn:
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
        labels_map = get_priority_labels_map(conn)

    wallet_cnt = 0
    pass_cnt = 0
    failed_cnt = 0
    wallet_revenue = 0

    for r in rows:
        p_code = (r.get("priority_type") or "NONE").upper()
        p_status = (r.get("priority_status") or "NONE").upper()
        r["priority_label"] = (
            labels_map.get(p_code, p_code) if (p_status == "APPROVED" and p_code != "NONE") else "Phổ thông"
        )
        r["transaction_code"] = r.get("usage_tx_code") or ""
        r["pass_code"] = r.get("pass_code") or ""
        r["vehicle_plate"] = r.get("vehicle_plate") or ""

        is_monthly = r["status"] == "SUCCESS" and (
            r.get("usage_payment_method") == "MONTHLY_PASS"
            or (int(r.get("amount") or 0) == 0 and "Vé Tháng" in (r.get("message") or ""))
        )
        if r["status"] != "SUCCESS":
            r["scan_category"] = "FAILED"
            err_c = r.get("error_code") or "FAILED"
            r["scan_category_label"] = f"Quét lỗi ({err_c})"
            r["signed_amount"] = 0
            r["amount_formatted"] = "0 VNĐ"
            failed_cnt += 1
        elif is_monthly:
            r["scan_category"] = "MONTHLY_PASS"
            r["scan_category_label"] = "Vé Tháng (0 VNĐ)"
            r["signed_amount"] = 0
            r["amount_formatted"] = "0 VNĐ (Vé Tháng)"
            pass_cnt += 1
        else:
            amt = int(r.get("amount") or 0)
            r["scan_category"] = "WALLET"
            r["scan_category_label"] = "Vé Lượt (Trừ ví)"
            r["signed_amount"] = -amt
            r["amount_formatted"] = f"-{format_vnd(amt)}" if amt else "0 VNĐ"
            wallet_cnt += 1
            wallet_revenue += amt

        r["balance_before_formatted"] = (
            format_vnd(r["balance_before"]) if r.get("balance_before") is not None else "—"
        )
        r["balance_after_formatted"] = (
            format_vnd(r["balance_after"]) if r.get("balance_after") is not None else "—"
        )

    return {
        "scan_logs": rows,
        "summary": {
            "total_count": len(rows),
            "wallet_success_count": wallet_cnt,
            "monthly_pass_count": pass_cnt,
            "failed_count": failed_cnt,
            "wallet_revenue": wallet_revenue,
            "wallet_revenue_formatted": format_vnd(wallet_revenue),
        },
    }


def list_admin_topups(
    status_filter: str = "",
    user_query: str = "",
    channel_filter: str = "",
    approval_mode_filter: str = "",
) -> list[dict]:
    from backend.services.topup_service import _enrich_topup_row

    with atomic_transaction() as conn:
        expire_stale_topups_in_tx(conn)
        sql = """
            SELECT tt.*, u.username, u.full_name AS user_name, u.email, a.full_name AS admin_name,
                   pp.name AS target_plan_name
            FROM topup_transactions tt
            JOIN users u ON u.id = tt.user_id
            LEFT JOIN users a ON a.id = tt.confirmed_by_admin_id
            LEFT JOIN pass_plans pp ON pp.id = tt.target_plan_id
            WHERE 1 = 1
        """
        params: list = []
        if status_filter:
            sql += " AND tt.status = ?"
            params.append(status_filter.upper())
        if channel_filter and channel_filter.upper() in ("AUTO", "MANUAL"):
            sql += " AND tt.topup_channel = ?"
            params.append(channel_filter.upper())
        if approval_mode_filter and approval_mode_filter.upper() in ("AUTO", "MANUAL"):
            sql += " AND tt.approval_mode = ?"
            params.append(approval_mode_filter.upper())
        if user_query:
            like = f"%{user_query.strip()}%"
            sql += " AND (u.username LIKE ? OR u.full_name LIKE ? OR tt.transaction_code LIKE ? OR tt.transfer_content LIKE ?)"
            params.extend([like, like, like, like])
        sql += " ORDER BY tt.id DESC LIMIT 200"
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())

    return [_enrich_topup_row(r) for r in rows]


def get_bank_settings() -> dict:
    with read_db() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM bank_settings WHERE id = 1").fetchone())
    return row or {}


def update_bank_settings(admin_id: int, admin_role: str, payload: dict, ip_address: str = "") -> dict:
    """Update receiving bank settings (Section 6: restricted to authorized Admin)."""
    if admin_role not in ("ADMIN", "SUPER_ADMIN"):
        raise AppError("FORBIDDEN", "Bạn không có quyền cập nhật thông tin ngân hàng nhận tiền.", 403)

    bank_name = str(payload.get("bank_name") or "").strip()
    bank_short_name = str(payload.get("bank_short_name") or "VCB").strip()[:20]
    bank_bin = "".join(ch for ch in str(payload.get("bank_bin") or "970436") if ch.isdigit()) or "970436"
    account_number = str(payload.get("account_number") or "").strip()
    account_holder = str(payload.get("account_holder") or "").strip().upper()
    bank_qr_url = str(payload.get("bank_qr_url") or "").strip()
    transfer_prefix = "".join(ch for ch in str(payload.get("transfer_prefix") or "VP").upper() if ch.isalnum())[:6] or "VP"
    payment_instructions = str(payload.get("payment_instructions") or "").strip()
    is_active = 1 if payload.get("is_active", True) in (True, 1, "1", "true") else 0

    if not bank_name or not account_number or not account_holder:
        raise AppError("INVALID_BANK_SETTINGS", "Tên ngân hàng, số tài khoản và chủ tài khoản không được để trống.", 400)

    now_iso = utc_now_iso()
    with atomic_transaction() as conn:
        conn.execute(
            """
            UPDATE bank_settings
            SET bank_name = ?, bank_short_name = ?, bank_bin = ?, account_number = ?,
                account_holder = ?, bank_qr_url = ?, transfer_prefix = ?,
                payment_instructions = ?, is_active = ?, updated_by_admin_id = ?, updated_at = ?
            WHERE id = 1
            """,
            (
                bank_name,
                bank_short_name,
                bank_bin,
                account_number,
                account_holder,
                bank_qr_url,
                transfer_prefix,
                payment_instructions,
                is_active,
                admin_id,
                now_iso,
            ),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, 'UPDATE_BANK_SETTINGS', 'BANK_SETTINGS', '1', ?, ?, ?)
            """,
            (
                admin_id,
                json.dumps(
                    {
                        "bank_name": bank_name,
                        "bank_short_name": bank_short_name,
                        "account_number": account_number,
                        "account_holder": account_holder,
                        "is_active": is_active,
                    },
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )
    return get_bank_settings()


def get_system_configuration() -> dict:
    with read_db() as conn:
        settings = get_system_settings_in_tx(conn)
        history = rows_to_dicts(
            conn.execute(
                """
                SELECT fh.*, u.full_name AS admin_name
                FROM fare_history fh
                LEFT JOIN users u ON u.id = fh.changed_by_admin_id
                ORDER BY fh.id DESC LIMIT 20
                """
            ).fetchall()
        )
    for h in history:
        h["old_fare_formatted"] = format_vnd(h["old_fare"])
        h["new_fare_formatted"] = format_vnd(h["new_fare"])
    return {"settings": settings, "fare_history": history}


def update_system_configuration(admin_id: int, payload: dict, ip_address: str = "") -> dict:
    """Update fare price (recording immutable Fare History), QR TTL, and notification settings."""
    now_iso = utc_now_iso()
    with atomic_transaction() as conn:
        current = get_system_settings_in_tx(conn)
        old_fare = int(current["fare_amount"])

        new_fare = (
            validate_positive_vnd_integer(payload["fare_amount"], "Giá lượt sử dụng")
            if "fare_amount" in payload
            else old_fare
        )
        qr_ttl = int(payload.get("qr_ttl_seconds", current["qr_ttl_seconds"]))
        low_bal = int(payload.get("low_balance_threshold", current["low_balance_threshold"]))
        notif_enabled = 1 if payload.get("notifications_enabled", current["notifications_enabled"]) in (True, 1, "1", "true") else 0

        if not (5 <= qr_ttl <= 600):
            raise AppError("INVALID_TTL", "Thời hạn token QR phải từ 5 đến 600 giây.", 400)
        if low_bal < 0:
            raise AppError("INVALID_THRESHOLD", "Ngưỡng cảnh báo số dư thấp không hợp lệ.", 400)

        fare_reason = str(payload.get("fare_change_reason") or "Cập nhật cấu hình giá vé").strip()[:200]

        conn.execute(
            """
            UPDATE system_settings
            SET fare_amount = ?, qr_ttl_seconds = ?, low_balance_threshold = ?,
                notifications_enabled = ?, updated_by_admin_id = ?, updated_at = ?
            WHERE id = 1
            """,
            (new_fare, qr_ttl, low_bal, notif_enabled, admin_id, now_iso),
        )

        if new_fare != old_fare:
            conn.execute(
                """
                INSERT INTO fare_history (old_fare, new_fare, reason, changed_by_admin_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (old_fare, new_fare, fare_reason, admin_id, now_iso),
            )
            # Re-evaluate active/insufficient card statuses against new fare
            conn.execute(
                """
                UPDATE virtual_cards
                SET status = CASE
                    WHEN (SELECT balance FROM wallets w WHERE w.user_id = virtual_cards.user_id) >= ? THEN 'ACTIVE'
                    ELSE 'INSUFFICIENT_BALANCE'
                END,
                updated_at = ?
                WHERE status IN ('ACTIVE', 'INSUFFICIENT_BALANCE')
                  AND (SELECT status FROM users u WHERE u.id = virtual_cards.user_id) = 'ACTIVE'
                """,
                (new_fare, now_iso),
            )

        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, 'UPDATE_SYSTEM_SETTINGS', 'SYSTEM_SETTINGS', '1', ?, ?, ?)
            """,
            (
                admin_id,
                json.dumps(
                    {
                        "old_fare": old_fare,
                        "new_fare": new_fare,
                        "qr_ttl_seconds": qr_ttl,
                        "low_balance_threshold": low_bal,
                        "notifications_enabled": notif_enabled,
                    },
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )

    return get_system_configuration()


def list_audit_logs(limit: int = 100) -> list[dict]:
    with read_db() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT al.*, u.username AS admin_username, u.full_name AS admin_name
                FROM audit_logs al
                JOIN users u ON u.id = al.admin_id
                ORDER BY al.id DESC LIMIT ?
                """,
                (min(max(1, limit), 500),),
            ).fetchall()
        )
    return rows


def list_support_requests(status_filter: str = "") -> list[dict]:
    with read_db() as conn:
        sql = """
            SELECT sr.*, u.username, u.full_name AS user_name, u.email, vc.card_number
            FROM support_requests sr
            JOIN users u ON u.id = sr.user_id
            LEFT JOIN virtual_cards vc ON vc.user_id = sr.user_id
            WHERE 1 = 1
        """
        params: list = []
        if status_filter:
            sql += " AND sr.status = ?"
            params.append(status_filter.upper())
        sql += " ORDER BY sr.id DESC LIMIT 100"
        return rows_to_dicts(conn.execute(sql, params).fetchall())


def resolve_support_request(admin_id: int, request_id: int, status: str, admin_note: str, ip_address: str = "") -> dict:
    status = (status or "RESOLVED").upper()
    if status not in ("OPEN", "IN_PROGRESS", "RESOLVED"):
        raise AppError("INVALID_STATUS", "Trạng thái yêu cầu hỗ trợ không hợp lệ.", 400)
    now_iso = utc_now_iso()
    with atomic_transaction() as conn:
        sr = conn.execute("SELECT * FROM support_requests WHERE id = ?", (request_id,)).fetchone()
        if not sr:
            raise AppError("NOT_FOUND", "Không tìm thấy yêu cầu hỗ trợ.", 404)
        conn.execute(
            """
            UPDATE support_requests
            SET status = ?, admin_note = ?, resolved_by_admin_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, (admin_note or "")[:400], admin_id, now_iso, request_id),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, 'UPDATE_SUPPORT_REQUEST', 'SUPPORT_REQUEST', ?, ?, ?, ?)
            """,
            (
                admin_id,
                str(request_id),
                json.dumps({"status": status, "admin_note": admin_note}, ensure_ascii=False),
                ip_address[:64],
                now_iso,
            ),
        )
        notif = create_notification_in_tx(
            conn,
            user_id=int(sr["user_id"]),
            notif_type="SUPPORT_UPDATE",
            title=f"Phản hồi yêu cầu hỗ trợ #{request_id}",
            message=f"Trạng thái: {status}. Phản hồi: {admin_note or 'Đã ghi nhận xử lý.'}",
            metadata={"support_id": request_id, "status": status},
        )
    if notif:
        emit_user_realtime_update(int(sr["user_id"]), "notification", notif)
    return {"id": request_id, "status": status}



def list_priority_requests_for_admin(status_filter: str = "") -> list[dict]:
    with read_db() as conn:
        labels_map = get_priority_labels_map(conn)
        sql = """
            SELECT pr.*, u.username, u.full_name AS user_name, u.email, u.vehicle_plate, vc.card_number
            FROM priority_requests pr
            JOIN users u ON u.id = pr.user_id
            LEFT JOIN virtual_cards vc ON vc.user_id = pr.user_id
            WHERE 1 = 1
        """
        params: list = []
        if status_filter and status_filter.upper() in ("PENDING", "APPROVED", "REJECTED"):
            sql += " AND pr.status = ?"
            params.append(status_filter.upper())
        sql += " ORDER BY pr.id DESC LIMIT 150"
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
    for r in rows:
        r["priority_label"] = labels_map.get(r["priority_type"], r["priority_type"])
    return rows


def admin_review_priority_request(
    admin_id: int,
    request_id: int,
    approve: bool,
    admin_note: str = "",
    ip_address: str = "",
) -> dict:
    now_dt = utc_now()
    now_iso = utc_now_iso()
    new_status = "APPROVED" if approve else "REJECTED"
    clean_note = (admin_note or ("Hồ sơ hợp lệ, đã kích hoạt ưu tiên" if approve else "Hồ sơ chưa hợp lệ")).strip()[:250]
    expires_iso = (now_dt + timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%S.%fZ") if approve else None
    post_events: list[tuple[int, str, dict]] = []

    with atomic_transaction() as conn:
        req = conn.execute("SELECT * FROM priority_requests WHERE id = ?", (request_id,)).fetchone()
        if not req:
            raise AppError("NOT_FOUND", "Không tìm thấy hồ sơ đăng ký đối tượng ưu tiên.", 404)
        if req["status"] != "PENDING":
            raise AppError("ALREADY_REVIEWED", f"Hồ sơ này đã được xử lý ({req['status']}).", 409)

        uid = int(req["user_id"])
        labels_map = get_priority_labels_map(conn)
        p_label = labels_map.get(req["priority_type"], req["priority_type"])

        conn.execute(
            """
            UPDATE priority_requests
            SET status = ?, admin_note = ?, reviewed_by_admin_id = ?, reviewed_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_status, clean_note, admin_id, now_iso, now_iso, request_id),
        )

        if approve:
            conn.execute(
                """
                UPDATE users
                SET priority_type = ?, priority_status = 'APPROVED',
                    priority_card_code = ?, priority_org = ?, priority_expires_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (req["priority_type"], req["id_card_code"], req["organization_name"], expires_iso, now_iso, uid),
            )
        else:
            conn.execute(
                """
                UPDATE users
                SET priority_status = 'REJECTED', updated_at = ?
                WHERE id = ?
                """,
                (now_iso, uid),
            )

        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, ?, 'PRIORITY_REQUEST', ?, ?, ?, ?)
            """,
            (
                admin_id,
                "APPROVE_PRIORITY" if approve else "REJECT_PRIORITY",
                str(request_id),
                json.dumps(
                    {"user_id": uid, "priority_type": req["priority_type"], "status": new_status, "note": clean_note},
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )

        notif = create_notification_in_tx(
            conn,
            user_id=uid,
            notif_type="PRIORITY_REVIEWED",
            title=f"Hồ sơ Đối tượng Ưu tiên: {'ĐÃ ĐƯỢC DUYỆT' if approve else 'TỪ CHỐI'}",
            message=(
                f"Đăng ký nhóm '{p_label}' đã được phê duyệt! Phản hồi: {clean_note}"
                if approve
                else f"Đăng ký nhóm '{p_label}' chưa được duyệt: {clean_note}"
            ),
            metadata={"request_id": request_id, "status": new_status, "priority_type": req["priority_type"]},
        )
        if notif:
            post_events.append((uid, "notification", notif))
        post_events.append((uid, "priority_updated", {"status": new_status, "priority_type": req["priority_type"]}))

    for uid, ev, data in post_events:
        emit_user_realtime_update(uid, ev, data)

    return {"id": request_id, "status": new_status, "priority_type": req["priority_type"]}


# --- DYNAMIC PRIORITY CATEGORIES MANAGEMENT & USER PRIORITY CSV BULK UPDATE ---


def list_admin_priority_categories() -> list[dict]:
    with read_db() as conn:
        cats = rows_to_dicts(conn.execute("SELECT * FROM priority_categories ORDER BY id ASC").fetchall())
        user_counts = {
            str(r["priority_type"]).upper(): int(r["cnt"])
            for r in conn.execute(
                "SELECT priority_type, COUNT(*) AS cnt FROM users WHERE role = 'USER' AND priority_status = 'APPROVED' GROUP BY priority_type"
            ).fetchall()
        }
        plans = rows_to_dicts(conn.execute("SELECT audience_mode, target_priority_types FROM pass_plans").fetchall())

    from backend.services.pass_service import parse_target_priority_types

    for c in cats:
        code = str(c["code"]).upper()
        c["approved_users_count"] = user_counts.get(code, 0)
        linked = 0
        for p in plans:
            if str(p.get("audience_mode") or "").upper() == "PRIORITY_ONLY":
                targets = parse_target_priority_types(p.get("target_priority_types"))
                if not targets or code in targets:
                    linked += 1
        c["linked_plans_count"] = linked
    return cats


def admin_upsert_priority_category(admin_id: int, payload: dict, ip_address: str = "") -> dict:
    cat_id = payload.get("id")
    raw_code = str(payload.get("code") or "").strip().upper()
    code = "".join(ch for ch in raw_code if ch.isalnum() or ch == "_")[:32]
    if code == "HSSV":
        code = "STUDENT"
    name = str(payload.get("name") or "").strip()[:100]
    description = str(payload.get("description") or "").strip()[:300]
    is_active = 1 if payload.get("is_active", True) in (True, 1, "1", "true") else 0
    user_selectable = 1 if payload.get("user_selectable", True) in (True, 1, "1", "true") else 0

    if len(code) < 2 or code == "NONE":
        raise AppError("INVALID_CATEGORY_CODE", "Mã đối tượng ưu tiên (>=2 ký tự, khác NONE) không hợp lệ.", 400)
    if len(name) < 2:
        raise AppError("INVALID_CATEGORY_NAME", "Tên hiển thị đối tượng ưu tiên phải từ 2 ký tự trở lên.", 400)

    now_iso = utc_now_iso()
    with atomic_transaction() as conn:
        if cat_id:
            existing = conn.execute("SELECT * FROM priority_categories WHERE id = ?", (int(cat_id),)).fetchone()
            if not existing:
                raise AppError("CATEGORY_NOT_FOUND", "Không tìm thấy đối tượng ưu tiên.", 404)
            old_code = str(existing["code"]).upper()
            # Keep code immutable if users already hold old_code and Admin changed code, or cascade cleanly
            if code != old_code:
                dup = conn.execute("SELECT 1 FROM priority_categories WHERE code = ? AND id != ?", (code, int(cat_id))).fetchone()
                if dup:
                    raise AppError("DUPLICATE_CATEGORY_CODE", f"Mã đối tượng '{code}' đã tồn tại.", 409)
                conn.execute("UPDATE users SET priority_type = ? WHERE priority_type = ?", (code, old_code))
                conn.execute("UPDATE priority_requests SET priority_type = ? WHERE priority_type = ?", (code, old_code))

            conn.execute(
                """
                UPDATE priority_categories
                SET code = ?, name = ?, description = ?, is_active = ?, user_selectable = ?, updated_at = ?
                WHERE id = ?
                """,
                (code, name, description, is_active, user_selectable, now_iso, int(cat_id)),
            )
            target_id = int(cat_id)
            action = "UPDATE_PRIORITY_CATEGORY"
        else:
            dup = conn.execute("SELECT 1 FROM priority_categories WHERE code = ?", (code,)).fetchone()
            if dup:
                raise AppError("DUPLICATE_CATEGORY_CODE", f"Mã đối tượng '{code}' đã tồn tại.", 409)
            cur = conn.execute(
                """
                INSERT INTO priority_categories (code, name, description, is_active, user_selectable, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (code, name, description, is_active, user_selectable, now_iso, now_iso),
            )
            target_id = int(cur.lastrowid)
            action = "CREATE_PRIORITY_CATEGORY"

        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, ?, 'PRIORITY_CATEGORY', ?, ?, ?, ?)
            """,
            (
                admin_id,
                action,
                str(target_id),
                json.dumps(
                    {
                        "code": code,
                        "name": name,
                        "is_active": is_active,
                        "user_selectable": user_selectable,
                    },
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )
        saved = row_to_dict(conn.execute("SELECT * FROM priority_categories WHERE id = ?", (target_id,)).fetchone())
    return saved


def admin_delete_priority_category(admin_id: int, category_id: int, ip_address: str = "") -> dict:
    now_iso = utc_now_iso()
    with atomic_transaction() as conn:
        cat = conn.execute("SELECT * FROM priority_categories WHERE id = ?", (int(category_id),)).fetchone()
        if not cat:
            raise AppError("CATEGORY_NOT_FOUND", "Không tìm thấy đối tượng ưu tiên.", 404)
        code = str(cat["code"]).upper()
        if code in ("STUDENT", "STAFF"):
            raise AppError(
                "CORE_CATEGORY_PROTECTED",
                f"Nhóm '{code}' là đối tượng mặc định hệ thống. Bạn có thể bấm Sửa để đổi tên hoặc tạm ẩn thay vì xóa.",
                400,
            )
        in_use = conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE priority_type = ?", (code,)).fetchone()["cnt"]
        if int(in_use) > 0:
            raise AppError(
                "CATEGORY_IN_USE",
                f"Đang có {in_use} người dùng thuộc nhóm '{code}'. Hãy chuyển đối tượng của họ hoặc tạm ẩn nhóm này.",
                409,
            )
        conn.execute("DELETE FROM priority_categories WHERE id = ?", (int(category_id),))
        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, 'DELETE_PRIORITY_CATEGORY', 'PRIORITY_CATEGORY', ?, ?, ?, ?)
            """,
            (
                admin_id,
                str(category_id),
                json.dumps({"code": code, "name": cat["name"]}, ensure_ascii=False),
                ip_address[:64],
                now_iso,
            ),
        )
    return {"deleted_id": int(category_id), "code": code}


def _normalize_priority_code_input(raw_type: str) -> str:
    val = (raw_type or "").strip().upper()
    if val in ("", "NONE", "NORMAL", "STANDARD", "PHỔ THÔNG", "PHO THONG", "0", "NULL"):
        return "NONE"
    if val in ("HSSV", "SINH VIÊN", "SINH VIEN", "HOC SINH"):
        return "STUDENT"
    return val


def admin_update_single_user_priority(
    admin_id: int,
    target_user_id: int,
    payload: dict,
    ip_address: str = "",
) -> dict:
    p_type = _normalize_priority_code_input(str(payload.get("priority_type") or "NONE"))
    raw_status = str(payload.get("priority_status") or "").strip().upper()
    card_code = str(payload.get("priority_card_code") or "").strip()[:50]
    org_name = str(payload.get("priority_org") or "").strip()[:120]

    if p_type == "NONE":
        p_status = "NONE"
    else:
        p_status = raw_status if raw_status in ("APPROVED", "PENDING", "REJECTED") else "APPROVED"

    now_dt = utc_now()
    now_iso = utc_now_iso()
    expires_iso = (now_dt + timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%S.%fZ") if p_status == "APPROVED" else None

    with atomic_transaction() as conn:
        u = conn.execute("SELECT id, username, role FROM users WHERE id = ?", (int(target_user_id),)).fetchone()
        if not u or u["role"] != "USER":
            raise AppError("USER_NOT_FOUND", "Không tìm thấy tài khoản hành khách.", 404)

        if p_type != "NONE":
            cat = conn.execute("SELECT code, name FROM priority_categories WHERE code = ?", (p_type,)).fetchone()
            if not cat:
                raise AppError("INVALID_PRIORITY_TYPE", f"Mã đối tượng ưu tiên '{p_type}' chưa được tạo.", 400)
            p_label = str(cat["name"])
        else:
            p_label = "Phổ thông"

        conn.execute(
            """
            UPDATE users
            SET priority_type = ?, priority_status = ?, priority_card_code = ?,
                priority_org = ?, priority_expires_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (p_type, p_status, card_code, org_name, expires_iso, now_iso, int(target_user_id)),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, 'UPDATE_USER_PRIORITY', 'USER', ?, ?, ?, ?)
            """,
            (
                admin_id,
                str(target_user_id),
                json.dumps(
                    {
                        "username": u["username"],
                        "priority_type": p_type,
                        "priority_status": p_status,
                        "priority_card_code": card_code,
                        "priority_org": org_name,
                    },
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )

    emit_user_realtime_update(
        int(target_user_id),
        "priority_updated",
        {"status": p_status, "priority_type": p_type, "priority_label": p_label},
    )
    return {
        "user_id": int(target_user_id),
        "priority_type": p_type,
        "priority_status": p_status,
        "priority_label": p_label,
    }


def admin_bulk_update_user_priority_csv(admin_id: int, csv_text: str, ip_address: str = "") -> dict:
    """Bulk-update users' Priority Passenger category & status from an uploaded/pasted CSV file."""
    content = (csv_text or "").lstrip("\ufeff").strip()
    if not content:
        raise AppError("EMPTY_CSV", "File CSV trống. Vui lòng chọn file .csv hợp lệ.", 400)

    first_line = content.splitlines()[0]
    delimiter = ";" if (";" in first_line and "," not in first_line) else ","
    reader = csv.DictReader(io.StringIO(content), delimiter=delimiter)
    if not reader.fieldnames:
        raise AppError("INVALID_CSV", "File CSV thiếu dòng tiêu đề cột (ví dụ: username,priority_type).", 400)

    now_dt = utc_now()
    now_iso = utc_now_iso()
    default_exp_iso = (now_dt + timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    total_rows = 0
    updated_count = 0
    unchanged_count = 0
    errors: list[dict] = []
    post_events: list[tuple[int, str, dict]] = []

    with atomic_transaction() as conn:
        valid_cats = {
            str(r["code"]).upper(): str(r["name"])
            for r in conn.execute("SELECT code, name FROM priority_categories").fetchall()
        }

        for row_idx, raw_row in enumerate(reader, start=2):
            if not raw_row or not any((v or "").strip() for v in raw_row.values()):
                continue
            total_rows += 1
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw_row.items()}

            uid_raw = row.get("user_id") or row.get("id") or ""
            uname = row.get("username") or ""
            email = row.get("email") or ""
            card_num = row.get("card_number") or row.get("ma_the_dien_tu") or ""

            if "priority_type" in row:
                raw_prio = row["priority_type"]
            elif "priority" in row:
                raw_prio = row["priority"]
            elif "doi_tuong" in row:
                raw_prio = row["doi_tuong"]
            elif "doi_tuong_uu_tien" in row:
                raw_prio = row["doi_tuong_uu_tien"]
            else:
                errors.append({"line": row_idx, "error": "Thiếu cột priority_type (mã đối tượng ưu tiên)."})
                continue

            p_type = _normalize_priority_code_input(raw_prio)
            if p_type != "NONE" and p_type not in valid_cats:
                errors.append(
                    {
                        "line": row_idx,
                        "identifier": uname or email or uid_raw,
                        "error": f"Mã đối tượng '{p_type}' không tồn tại (hợp lệ: NONE, {', '.join(sorted(valid_cats))}).",
                    }
                )
                continue

            target = None
            if uid_raw and uid_raw.isdigit():
                target = conn.execute("SELECT * FROM users WHERE id = ? AND role = 'USER'", (int(uid_raw),)).fetchone()
            if not target and uname:
                target = conn.execute("SELECT * FROM users WHERE username = ? AND role = 'USER'", (uname,)).fetchone()
            if not target and email:
                target = conn.execute("SELECT * FROM users WHERE email = ? AND role = 'USER'", (email,)).fetchone()
            if not target and card_num:
                target = conn.execute(
                    """
                    SELECT u.* FROM users u
                    JOIN virtual_cards vc ON vc.user_id = u.id
                    WHERE vc.card_number = ? AND u.role = 'USER'
                    """,
                    (card_num,),
                ).fetchone()

            if not target:
                errors.append(
                    {
                        "line": row_idx,
                        "identifier": uname or email or card_num or uid_raw or "(trống)",
                        "error": "Không tìm thấy User khớp user_id / username / email / card_number.",
                    }
                )
                continue

            raw_st = (row.get("priority_status") or row.get("trang_thai_uu_tien") or "").upper()
            if p_type == "NONE":
                p_status = "NONE"
            elif raw_st in ("PENDING", "REJECTED"):
                p_status = raw_st
            else:
                # Default to APPROVED whenever a priority_type != NONE is assigned via Admin CSV!
                p_status = "APPROVED"

            new_card_code = (
                row["priority_card_code"][:50]
                if "priority_card_code" in row and row["priority_card_code"] != ""
                else ("" if p_type == "NONE" else str(target["priority_card_code"] or ""))
            )
            new_org = (
                row["priority_org"][:120]
                if "priority_org" in row and row["priority_org"] != ""
                else ("" if p_type == "NONE" else str(target["priority_org"] or ""))
            )

            if (
                str(target["priority_type"] or "NONE").upper() == p_type
                and str(target["priority_status"] or "NONE").upper() == p_status
                and str(target["priority_card_code"] or "") == new_card_code
                and str(target["priority_org"] or "") == new_org
            ):
                unchanged_count += 1
                continue

            exp_val = default_exp_iso if p_status == "APPROVED" else None
            conn.execute(
                """
                UPDATE users
                SET priority_type = ?, priority_status = ?, priority_card_code = ?,
                    priority_org = ?, priority_expires_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (p_type, p_status, new_card_code, new_org, exp_val, now_iso, int(target["id"])),
            )
            updated_count += 1
            p_label = valid_cats.get(p_type, "Phổ thông")
            post_events.append(
                (
                    int(target["id"]),
                    "priority_updated",
                    {"status": p_status, "priority_type": p_type, "priority_label": p_label},
                )
            )

        conn.execute(
            """
            INSERT INTO audit_logs (admin_id, action, target_type, target_id, metadata_json, ip_address, created_at)
            VALUES (?, 'BULK_UPDATE_USER_PRIORITY', 'USERS_CSV', 'BULK', ?, ?, ?)
            """,
            (
                admin_id,
                json.dumps(
                    {
                        "total_rows": total_rows,
                        "updated_count": updated_count,
                        "unchanged_count": unchanged_count,
                        "error_count": len(errors),
                    },
                    ensure_ascii=False,
                ),
                ip_address[:64],
                now_iso,
            ),
        )

    for uid, ev, data in post_events:
        emit_user_realtime_update(uid, ev, data)

    return {
        "total_rows": total_rows,
        "updated_count": updated_count,
        "unchanged_count": unchanged_count,
        "error_count": len(errors),
        "errors": errors[:30],
    }
