"""Dynamic single-use QR generation, verification, Monthly Pass 0 VND priority & atomic 4.000 VND fare deduction."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import timedelta

from backend.database import atomic_transaction, read_db
from backend.services import AppError
from backend.services.card_wallet_service import (
    compute_card_status,
    create_notification_in_tx,
    emit_user_realtime_update,
    get_system_settings_in_tx,
    sync_card_status_in_tx,
)
from backend.services.pass_service import get_active_pass_in_tx, get_active_pass_readonly
from backend.utils.formatters import format_vnd, generate_tx_code, parse_iso, utc_now, utc_now_iso
from backend.utils.qr_svg import generate_qr_svg_data_uri
from backend.utils.realtime import realtime_broker
from backend.utils.security import (
    create_signed_qr_token,
    sha256_hex,
    verify_signed_qr_token_structure,
)


def _issue_qr_token_in_tx(
    conn: sqlite3.Connection,
    user_id: int,
    card_id: int,
    card_version: int,
    ttl_seconds: int,
    qr_hmac_secret: str,
    ticket_mode: str = "SINGLE",
) -> dict:
    """Revoke any existing ACTIVE QR token for (card_id, ticket_mode) and issue one fresh single-use token."""
    mode = "MONTHLY" if str(ticket_mode or "").upper() == "MONTHLY" else "SINGLE"
    now_dt = utc_now()
    now_iso = utc_now_iso()
    # Add a 1-second network jitter grace when using short (<=10s) auto-reset cycles
    # while returning the exact ttl_seconds (e.g. 5s) so the UI rotates strictly every 5s.
    effective_expiry_seconds = ttl_seconds + 1 if ttl_seconds <= 10 else ttl_seconds
    expires_dt = now_dt + timedelta(seconds=effective_expiry_seconds)
    expires_iso = expires_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    conn.execute(
        "UPDATE qr_tokens SET status = 'REVOKED' WHERE card_id = ? AND ticket_mode = ? AND status = 'ACTIVE'",
        (card_id, mode),
    )

    raw_token, token_hash = create_signed_qr_token(qr_hmac_secret)
    cur = conn.execute(
        """
        INSERT INTO qr_tokens (user_id, card_id, card_version, ticket_mode, token_hash, expires_at, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
        """,
        (user_id, card_id, card_version, mode, token_hash, expires_iso, now_iso),
    )
    return {
        "token_id": int(cur.lastrowid),
        "ticket_mode": mode,
        "qr_token": raw_token,
        "qr_svg_data_uri": generate_qr_svg_data_uri(raw_token, box_size=9, border=3),
        "expires_at": expires_iso,
        "ttl_seconds": ttl_seconds,
    }


def issue_or_refresh_user_qr(
    user_id: int,
    qr_hmac_secret: str,
    ticket_mode: str | None = None,
) -> dict:
    """Issue a single-use Dynamic QR code for either SINGLE (Vé lượt) or MONTHLY (Vé tháng) tab."""
    requested_mode = str(ticket_mode).upper().strip() if ticket_mode else ""

    with atomic_transaction() as conn:
        settings = get_system_settings_in_tx(conn)
        fare = int(settings["fare_amount"])
        ttl = int(settings["qr_ttl_seconds"])
        now_iso = utc_now_iso()

        conn.execute(
            "UPDATE qr_tokens SET status = 'EXPIRED' WHERE user_id = ? AND status = 'ACTIVE' AND expires_at <= ?",
            (user_id, now_iso),
        )

        user = conn.execute("SELECT id, status, full_name FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            raise AppError("USER_NOT_FOUND", "Không tìm thấy người dùng.", 404)

        wallet = conn.execute("SELECT id, balance, status FROM wallets WHERE user_id = ?", (user_id,)).fetchone()
        active_pass = get_active_pass_in_tx(conn, user_id)
        card = sync_card_status_in_tx(conn, user_id)
        balance = int(wallet["balance"])

        if user["status"] == "SUSPENDED" or wallet["status"] == "LOCKED":
            raise AppError(
                "SUSPENDED_ACCOUNT",
                "Tài khoản đang bị tạm khóa. Không thể kích hoạt mã QR.",
                403,
                {"card_status": "SUSPENDED", "balance": balance, "balance_formatted": format_vnd(balance)},
            )

        if user["status"] != "ACTIVE":
            raise AppError(
                "ACCOUNT_PENDING",
                "Tài khoản đang chờ xác minh.",
                403,
                {"card_status": card["status"], "balance": balance, "balance_formatted": format_vnd(balance)},
            )

        # Determine effective ticket_mode
        if requested_mode == "MONTHLY":
            if active_pass is None:
                raise AppError(
                    "NO_ACTIVE_PASS",
                    "Bạn chưa có Vé Tháng đang hiệu lực. Hãy nạp hoặc đăng ký Vé Tháng để mở mã QR Vé Tháng!",
                    400,
                    {"ticket_mode": "MONTHLY", "has_active_pass": False, "balance": balance},
                )
            effective_mode = "MONTHLY"
        elif requested_mode == "SINGLE":
            if balance < fare:
                raise AppError(
                    "INSUFFICIENT_BALANCE",
                    f"Số dư ví vé lượt ({format_vnd(balance)}) dưới mức tối thiểu {format_vnd(fare)}. Vui lòng nạp thêm tiền!",
                    400,
                    {
                        "ticket_mode": "SINGLE",
                        "card_status": card["status"],
                        "balance": balance,
                        "balance_formatted": format_vnd(balance),
                        "required_fare": fare,
                        "required_fare_formatted": format_vnd(fare),
                    },
                )
            effective_mode = "SINGLE"
        else:
            # Smart default when ticket_mode is omitted
            if active_pass is not None:
                effective_mode = "MONTHLY"
            elif balance >= fare:
                effective_mode = "SINGLE"
            else:
                raise AppError(
                    "INSUFFICIENT_BALANCE",
                    f"Số dư hiện tại ({format_vnd(balance)}) dưới mức tối thiểu {format_vnd(fare)} và chưa có Vé Tháng.",
                    400,
                    {
                        "card_status": "INSUFFICIENT_BALANCE",
                        "balance": balance,
                        "balance_formatted": format_vnd(balance),
                        "required_fare": fare,
                        "required_fare_formatted": format_vnd(fare),
                    },
                )

        issued = _issue_qr_token_in_tx(
            conn=conn,
            user_id=user_id,
            card_id=int(card["id"]),
            card_version=int(card["card_version"]),
            ttl_seconds=ttl,
            qr_hmac_secret=qr_hmac_secret,
            ticket_mode=effective_mode,
        )

    is_monthly_qr = effective_mode == "MONTHLY"
    return {
        **issued,
        "card_number": card["card_number"],
        "card_status": "ACTIVE",
        "ticket_mode": effective_mode,
        "has_active_pass": active_pass is not None,
        "active_pass": active_pass,
        "balance": balance,
        "balance_formatted": format_vnd(balance),
        "fare_amount": 0 if is_monthly_qr else fare,
        "fare_formatted": "0 VNĐ (Vé Tháng)" if is_monthly_qr else format_vnd(fare),
        "qr_active": True,
    }


def get_current_qr_status(user_id: int, qr_hmac_secret: str, issue_if_missing: bool = False) -> dict:
    """Inspect active QR metadata for User's Virtual Card; optionally issue if eligible and missing."""
    now_dt = utc_now()
    now_iso = utc_now_iso()
    with read_db() as conn:
        settings = get_system_settings_in_tx(conn)
        fare = int(settings["fare_amount"])
        user = conn.execute("SELECT id, status FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            raise AppError("USER_NOT_FOUND", "Không tìm thấy người dùng.", 404)
        wallet = conn.execute("SELECT balance, status FROM wallets WHERE user_id = ?", (user_id,)).fetchone()
        card = conn.execute("SELECT * FROM virtual_cards WHERE user_id = ?", (user_id,)).fetchone()
        active_pass = get_active_pass_readonly(conn, user_id)

        balance = int(wallet["balance"])
        eff_status = "SUSPENDED" if wallet["status"] == "LOCKED" else user["status"]
        card_status = compute_card_status(eff_status, balance, fare, has_active_pass=(active_pass is not None))

        active_rows = conn.execute(
            """
            SELECT id, ticket_mode, expires_at, created_at FROM qr_tokens
            WHERE card_id = ? AND status = 'ACTIVE' AND expires_at > ?
            ORDER BY id DESC
            """,
            (card["id"], now_iso),
        ).fetchall()
        active_row = active_rows[0] if active_rows else None
        active_tokens_by_mode = {"SINGLE": None, "MONTHLY": None}
        for ar in active_rows:
            m = str(ar["ticket_mode"] or "SINGLE").upper()
            if m in active_tokens_by_mode and active_tokens_by_mode[m] is None:
                active_tokens_by_mode[m] = int(ar["id"])

        last_usage_row = conn.execute(
            """
            SELECT id, transaction_code, qr_token_id, amount, payment_method, balance_after, created_at
            FROM usage_transactions
            WHERE user_id = ? AND status = 'SUCCESS'
            ORDER BY id DESC LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        last_usage = None
        if last_usage_row:
            is_mp = last_usage_row["payment_method"] == "MONTHLY_PASS"
            last_usage = {
                "id": int(last_usage_row["id"]),
                "transaction_code": last_usage_row["transaction_code"],
                "qr_token_id": int(last_usage_row["qr_token_id"]),
                "ticket_mode": "MONTHLY" if is_mp else "SINGLE",
                "payment_method": last_usage_row["payment_method"],
                "amount": int(last_usage_row["amount"]),
                "amount_formatted": "0 VNĐ (Vé Tháng)" if is_mp else f"-{format_vnd(last_usage_row['amount'])}",
                "balance_after": int(last_usage_row["balance_after"]),
                "balance_formatted": format_vnd(last_usage_row["balance_after"]),
                "scanned_at": last_usage_row["created_at"],
            }

    if card_status == "ACTIVE" and issue_if_missing and active_row is None:
        return issue_or_refresh_user_qr(user_id, qr_hmac_secret)

    remaining_seconds = 0
    if active_row:
        raw_rem = max(0, int((parse_iso(active_row["expires_at"]) - now_dt).total_seconds()))
        remaining_seconds = min(int(settings["qr_ttl_seconds"]), raw_rem)

    return {
        "card_number": card["card_number"],
        "card_status": card_status,
        "qr_eligible": card_status == "ACTIVE",
        "has_active_pass": active_pass is not None,
        "active_pass": active_pass,
        "has_active_token": bool(active_row and card_status == "ACTIVE"),
        "active_token_id": active_row["id"] if active_row and card_status == "ACTIVE" else None,
        "active_tokens": active_tokens_by_mode if card_status == "ACTIVE" else {"SINGLE": None, "MONTHLY": None},
        "last_usage": last_usage,
        "expires_at": active_row["expires_at"] if active_row and card_status == "ACTIVE" else None,
        "remaining_seconds": remaining_seconds if card_status == "ACTIVE" else 0,
        "balance": balance,
        "balance_formatted": format_vnd(balance),
        "fare_amount": 0 if active_pass else fare,
        "fare_formatted": "0 VNĐ (Vé Tháng)" if active_pass else format_vnd(fare),
    }


def _record_failed_scan(
    conn: sqlite3.Connection,
    admin_id: int,
    error_code: str,
    message: str,
    idempotency_key: str = "",
    user_id: int | None = None,
    card_number: str = "",
    balance_before: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO scan_logs (
            admin_id, user_id, card_number, idempotency_key, status,
            error_code, message, amount, balance_before, balance_after, created_at
        ) VALUES (?, ?, ?, ?, 'FAILED', ?, ?, 0, ?, ?, ?)
        """,
        (
            admin_id,
            user_id,
            card_number,
            idempotency_key,
            error_code,
            message,
            balance_before,
            balance_before,
            utc_now_iso(),
        ),
    )


def scan_and_deduct_qr(
    admin_id: int,
    raw_qr_token: str,
    qr_hmac_secret: str,
    idempotency_key: str | None = None,
    scan_cooldown_seconds: int = 0,
) -> dict:
    """Execute atomic QR verification with Monthly Pass (0 VND) priority or 4.000 VND Wallet deduction."""
    raw_qr_token = (raw_qr_token or "").strip()
    idem_key = (idempotency_key or "").strip() or f"SCAN-{secrets.token_hex(12)}"

    if not verify_signed_qr_token_structure(raw_qr_token, qr_hmac_secret):
        with atomic_transaction() as conn:
            admin = conn.execute("SELECT id, role, status FROM users WHERE id = ?", (admin_id,)).fetchone()
            if not admin or admin["role"] not in ("ADMIN", "SUPER_ADMIN") or admin["status"] != "ACTIVE":
                raise AppError("FORBIDDEN", "Bạn không có quyền sử dụng thiết bị quét QR.", 403)
            _record_failed_scan(
                conn,
                admin_id=admin_id,
                error_code="INVALID_QR",
                message="Mã QR không hợp lệ hoặc không thuộc hệ thống VeloPass.",
                idempotency_key=idem_key,
            )
        realtime_broker.publish_to_admins(
            "scan_completed",
            {"status": "FAILED", "error_code": "INVALID_QR", "message": "Mã QR không hợp lệ."},
        )
        raise AppError("INVALID_QR", "Mã QR không hợp lệ hoặc không thuộc hệ thống VeloPass.", 400)

    token_hash = sha256_hex(raw_qr_token)
    post_commit_user_events: list[tuple[int, str, dict]] = []
    post_commit_admin_event: dict | None = None

    with atomic_transaction() as conn:
        admin = conn.execute(
            "SELECT id, username, full_name, role, status FROM users WHERE id = ?",
            (admin_id,),
        ).fetchone()
        if not admin or admin["role"] not in ("ADMIN", "SUPER_ADMIN") or admin["status"] != "ACTIVE":
            raise AppError("FORBIDDEN", "Tài khoản quản trị không hợp lệ hoặc đã bị khóa.", 403)

        existing_tx = conn.execute(
            """
            SELECT ut.*, u.full_name AS user_full_name, u.username AS user_username, vc.card_number, vc.status AS card_status
            FROM usage_transactions ut
            JOIN users u ON u.id = ut.user_id
            JOIN virtual_cards vc ON vc.id = ut.card_id
            WHERE ut.idempotency_key = ?
            """,
            (idem_key,),
        ).fetchone()
        if existing_tx:
            is_pass = existing_tx["payment_method"] == "MONTHLY_PASS"
            return {
                "status": "SUCCESS",
                "idempotent_replay": True,
                "payment_method": existing_tx["payment_method"],
                "transaction_code": existing_tx["transaction_code"],
                "user_id": existing_tx["user_id"],
                "user_name": existing_tx["user_full_name"],
                "username": existing_tx["user_username"],
                "card_number": existing_tx["card_number"],
                "card_status_after": existing_tx["card_status"],
                "amount": int(existing_tx["amount"]),
                "amount_formatted": "0 VNĐ (Vé Tháng)" if is_pass else f"-{format_vnd(existing_tx['amount'])}",
                "balance_before": int(existing_tx["balance_before"]),
                "balance_before_formatted": format_vnd(existing_tx["balance_before"]),
                "balance_after": int(existing_tx["balance_after"]),
                "balance_after_formatted": format_vnd(existing_tx["balance_after"]),
                "scanned_at": existing_tx["created_at"],
                "qr_reissued": existing_tx["card_status"] == "ACTIVE",
            }

        settings = get_system_settings_in_tx(conn)
        fare = int(settings["fare_amount"])
        ttl = int(settings["qr_ttl_seconds"])
        low_threshold = int(settings["low_balance_threshold"])
        now_dt = utc_now()
        now_iso = utc_now_iso()

        qr_row = conn.execute("SELECT * FROM qr_tokens WHERE token_hash = ?", (token_hash,)).fetchone()
        if not qr_row:
            _record_failed_scan(
                conn,
                admin_id=admin_id,
                error_code="INVALID_QR",
                message="Không tìm thấy mã QR trong hệ thống.",
                idempotency_key=idem_key,
            )
            rejected: AppError | None = AppError("INVALID_QR", "Mã QR không tồn tại hoặc không hợp lệ.", 400)
        else:
            rejected = None

        active_pass = None
        if rejected is None:
            user_id = int(qr_row["user_id"])
            user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            card = conn.execute("SELECT * FROM virtual_cards WHERE id = ?", (qr_row["card_id"],)).fetchone()
            wallet = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (user_id,)).fetchone()

            if not user or not card or not wallet:
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    error_code="USER_NOT_FOUND",
                    message="Không tìm thấy hồ sơ người dùng liên kết với thẻ.",
                    idempotency_key=idem_key,
                )
                rejected = AppError("USER_NOT_FOUND", "Không tìm thấy người dùng liên kết với mã QR.", 404)
            else:
                active_pass = get_active_pass_in_tx(conn, user_id)

        if rejected is None:
            card_number = card["card_number"]
            balance_before = int(wallet["balance"])
            qr_ticket_mode = qr_row["ticket_mode"] if "ticket_mode" in qr_row.keys() else "SINGLE"

            if qr_row["status"] == "USED" or qr_row["used_at"] is not None:
                prev_tx = conn.execute(
                    """
                    SELECT transaction_code, created_at, amount, payment_method
                    FROM usage_transactions
                    WHERE qr_token_id = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (qr_row["id"],),
                ).fetchone()
                used_at_val = qr_row["used_at"] or (prev_tx["created_at"] if prev_tx else None)
                prev_tx_code = prev_tx["transaction_code"] if prev_tx else None
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    user_id=user_id,
                    card_number=card_number,
                    balance_before=balance_before,
                    error_code="QR_ALREADY_USED",
                    message="Mã QR này đã được quét sử dụng trước đó (Báo trùng mã).",
                    idempotency_key=idem_key,
                )
                rejected = AppError(
                    "QR_ALREADY_USED",
                    "Mã QR này đã được sử dụng trước đó. Không thể quét lại!",
                    409,
                    {
                        "already_used": True,
                        "user_name": user["full_name"],
                        "card_number": card_number,
                        "used_at": used_at_val,
                        "previous_transaction_code": prev_tx_code,
                    },
                )
            elif qr_row["status"] == "REVOKED":
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    user_id=user_id,
                    card_number=card_number,
                    balance_before=balance_before,
                    error_code="EXPIRED_QR",
                    message=f"Mã QR cũ đã bị thu hồi do thẻ đã tự động làm mới sau {ttl} giây.",
                    idempotency_key=idem_key,
                )
                rejected = AppError(
                    "EXPIRED_QR",
                    f"Mã QR đã hết hiệu lực (mã tự động đổi mới mỗi {ttl} giây). Vui lòng quét mã mới nhất!",
                    400,
                )
            elif qr_row["status"] == "EXPIRED" or parse_iso(qr_row["expires_at"]) <= now_dt:
                conn.execute(
                    "UPDATE qr_tokens SET status = 'EXPIRED' WHERE id = ? AND status = 'ACTIVE'",
                    (qr_row["id"],),
                )
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    user_id=user_id,
                    card_number=card_number,
                    balance_before=balance_before,
                    error_code="EXPIRED_QR",
                    message=f"Mã QR đã hết thời hạn hiệu lực ({ttl} giây).",
                    idempotency_key=idem_key,
                )
                rejected = AppError(
                    "EXPIRED_QR",
                    f"Mã QR đã hết hạn ({ttl} giây). Vui lòng quét mã QR mới trên màn hình hành khách!",
                    400,
                )
            elif user["status"] == "SUSPENDED" or wallet["status"] == "LOCKED":
                conn.execute("UPDATE qr_tokens SET status = 'REVOKED' WHERE id = ?", (qr_row["id"],))
                conn.execute(
                    "UPDATE virtual_cards SET status = 'SUSPENDED', updated_at = ? WHERE id = ?",
                    (now_iso, card["id"]),
                )
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    user_id=user_id,
                    card_number=card_number,
                    balance_before=balance_before,
                    error_code="SUSPENDED_ACCOUNT",
                    message="Tài khoản thẻ đang bị khóa bởi Quản trị viên.",
                    idempotency_key=idem_key,
                )
                rejected = AppError("SUSPENDED_ACCOUNT", "Tài khoản người dùng đang bị khóa.", 403)
            elif user["status"] != "ACTIVE" or int(qr_row["card_version"]) != int(card["card_version"]):
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    user_id=user_id,
                    card_number=card_number,
                    balance_before=balance_before,
                    error_code="INVALID_QR",
                    message="Trạng thái tài khoản hoặc phiên bản thẻ không hợp lệ.",
                    idempotency_key=idem_key,
                )
                rejected = AppError("INVALID_QR", "Thẻ chưa sẵn sàng sử dụng hoặc phiên bản mã QR không khớp.", 400)
            elif qr_ticket_mode == "MONTHLY" and active_pass is None:
                conn.execute("UPDATE qr_tokens SET status = 'REVOKED' WHERE id = ?", (qr_row["id"],))
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    user_id=user_id,
                    card_number=card_number,
                    balance_before=balance_before,
                    error_code="EXPIRED_QR",
                    message="Mã QR Vé Tháng đã hết hạn gói hoặc không còn hiệu lực.",
                    idempotency_key=idem_key,
                )
                rejected = AppError("EXPIRED_QR", "Vé Tháng của hành khách đã hết hạn hiệu lực.", 400)
            elif qr_ticket_mode == "SINGLE" and balance_before < fare:
                conn.execute("UPDATE qr_tokens SET status = 'REVOKED' WHERE id = ?", (qr_row["id"],))
                sync_card_status_in_tx(conn, user_id)
                _record_failed_scan(
                    conn,
                    admin_id=admin_id,
                    user_id=user_id,
                    card_number=card_number,
                    balance_before=balance_before,
                    error_code="INSUFFICIENT_BALANCE",
                    message=f"Số dư ví vé lượt không đủ ({format_vnd(balance_before)} < {format_vnd(fare)}).",
                    idempotency_key=idem_key,
                )
                rejected = AppError(
                    "INSUFFICIENT_BALANCE",
                    f"Số dư ví vé lượt không đủ để qua cổng ({format_vnd(balance_before)} / cần {format_vnd(fare)}).",
                    400,
                )

        if rejected is None and scan_cooldown_seconds > 0:
            last_ok = conn.execute(
                """
                SELECT id, created_at FROM usage_transactions
                WHERE card_id = ? AND status = 'SUCCESS'
                ORDER BY id DESC LIMIT 1
                """,
                (card["id"],),
            ).fetchone()
            if last_ok:
                elapsed_sec = (now_dt - parse_iso(last_ok["created_at"])).total_seconds()
                if 0 <= elapsed_sec < scan_cooldown_seconds:
                    remain_wait = max(1, int(scan_cooldown_seconds - elapsed_sec + 0.99))
                    _record_failed_scan(
                        conn,
                        admin_id=admin_id,
                        user_id=user_id,
                        card_number=card_number,
                        balance_before=balance_before,
                        error_code="SCAN_COOLDOWN_ACTIVE",
                        message=f"Chặn quét trùng: thẻ vừa qua cổng {int(elapsed_sec)}s trước (chờ thêm {remain_wait}s).",
                        idempotency_key=idem_key,
                    )
                    rejected = AppError(
                        "SCAN_COOLDOWN_ACTIVE",
                        f"Thẻ này vừa quét qua cổng cách đây {int(elapsed_sec)} giây — hệ thống tạm chặn quét lại trong {remain_wait} giây để chống trừ tiền trùng!",
                        429,
                        {"retry_after_seconds": remain_wait},
                    )

        if rejected is None:
            claim_cur = conn.execute(
                """
                UPDATE qr_tokens
                SET status = 'USED', used_at = ?
                WHERE id = ? AND status = 'ACTIVE' AND used_at IS NULL AND expires_at > ?
                """,
                (now_iso, qr_row["id"], now_iso),
            )
            if claim_cur.rowcount != 1:
                raise AppError("QR_ALREADY_USED", "Mã QR này vừa được xử lý ở thiết bị khác.", 409)

            usage_tx_code = generate_tx_code("USE")

            if qr_ticket_mode == "MONTHLY" and active_pass is not None:
                payment_method = "MONTHLY_PASS"
                effective_amount = 0
                balance_after = balance_before
                pass_id = int(active_pass["id"])

                conn.execute(
                    "UPDATE user_passes SET trips_used = trips_used + 1, updated_at = ? WHERE id = ?",
                    (now_iso, pass_id),
                )
                if active_pass["max_trips"] is not None and (int(active_pass["trips_used"]) + 1) >= int(active_pass["max_trips"]):
                    conn.execute(
                        "UPDATE user_passes SET status = 'EXPIRED', updated_at = ? WHERE id = ?",
                        (now_iso, pass_id),
                    )
            else:
                payment_method = "WALLET"
                effective_amount = fare
                pass_id = None

                deduct_cur = conn.execute(
                    """
                    UPDATE wallets
                    SET balance = balance - ?,
                        total_spent = total_spent + ?,
                        updated_at = ?
                    WHERE id = ? AND user_id = ? AND status = 'ACTIVE' AND balance >= ?
                    """,
                    (fare, fare, now_iso, wallet["id"], user_id, fare),
                )
                if deduct_cur.rowcount != 1:
                    raise AppError("INSUFFICIENT_BALANCE", "Số dư ví không đủ để thực hiện giao dịch.", 400)
                balance_after = balance_before - fare

                wallet_tx_code = generate_tx_code("WLT")
                conn.execute(
                    """
                    INSERT INTO wallet_transactions (
                        transaction_code, user_id, wallet_id, transaction_type, approval_mode,
                        amount, balance_before, balance_after, reference_type, reference_id,
                        admin_id, description, created_at
                    ) VALUES (?, ?, ?, 'USAGE', 'AUTO', ?, ?, ?, 'USAGE_TRANSACTION', ?, ?, ?, ?)
                    """,
                    (
                        wallet_tx_code,
                        user_id,
                        wallet["id"],
                        fare,
                        balance_before,
                        balance_after,
                        usage_tx_code,
                        admin_id,
                        f"Quét Vé Lượt thẻ {card_number} qua cổng kiểm soát (-{format_vnd(fare)})",
                        now_iso,
                    ),
                )

            usage_cur = conn.execute(
                """
                INSERT INTO usage_transactions (
                    transaction_code, user_id, card_id, qr_token_id, admin_id,
                    amount, payment_method, pass_id, balance_before, balance_after,
                    idempotency_key, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'SUCCESS', ?)
                """,
                (
                    usage_tx_code,
                    user_id,
                    card["id"],
                    qr_row["id"],
                    admin_id,
                    effective_amount,
                    payment_method,
                    pass_id,
                    balance_before,
                    balance_after,
                    idem_key,
                    now_iso,
                ),
            )
            usage_id = int(usage_cur.lastrowid)

            remaining_pass = get_active_pass_in_tx(conn, user_id)
            # CRITICAL ANTI-RESCAN RULE:
            # Never silently auto-issue a brand-new ACTIVE QR token right after a scan!
            # Doing so caused the passenger's phone to swap immediately to a fresh live QR
            # while still held in front of the Admin camera, resulting in accidental double charges.
            # Instead, keep all tokens for this mode revoked/used until the passenger explicitly
            # taps "Tạo mã QR mới cho lượt tiếp theo" (POST /api/qr/issue).
            conn.execute(
                "UPDATE qr_tokens SET status = 'REVOKED' WHERE card_id = ? AND ticket_mode = ? AND status = 'ACTIVE'",
                (card["id"], qr_ticket_mode),
            )
            can_reissue_next = (
                (remaining_pass is not None) if qr_ticket_mode == "MONTHLY" else (balance_after >= fare)
            )
            next_qr_bundle = None

            new_card_status = compute_card_status(
                "ACTIVE", balance_after, fare, has_active_pass=(remaining_pass is not None)
            )

            conn.execute(
                "UPDATE virtual_cards SET status = ?, updated_at = ? WHERE id = ?",
                (new_card_status, now_iso, card["id"]),
            )

            scan_msg = (
                f"Quét hợp lệ bằng Vé Tháng {active_pass['pass_code']} (0 VNĐ)"
                if payment_method == "MONTHLY_PASS"
                else f"Quét hợp lệ thẻ {card_number} (-{format_vnd(fare)})"
            )
            conn.execute(
                """
                INSERT INTO scan_logs (
                    admin_id, user_id, card_number, usage_transaction_id, idempotency_key,
                    status, error_code, message, amount, balance_before, balance_after, created_at
                ) VALUES (?, ?, ?, ?, ?, 'SUCCESS', '', ?, ?, ?, ?, ?)
                """,
                (
                    admin_id,
                    user_id,
                    card_number,
                    usage_id,
                    idem_key,
                    scan_msg,
                    effective_amount,
                    balance_before,
                    balance_after,
                    now_iso,
                ),
            )

            if payment_method == "MONTHLY_PASS":
                n_used = create_notification_in_tx(
                    conn,
                    user_id=user_id,
                    notif_type="QR_USED_PASS",
                    title="Qua cổng bằng Vé Tháng (0 VNĐ)",
                    message=(
                        f"Lượt đi {usage_tx_code} được miễn phí bằng {active_pass['plan_name']}. "
                        f"Số dư ví giữ nguyên {format_vnd(balance_after)}."
                    ),
                    metadata={"transaction_code": usage_tx_code, "payment_method": "MONTHLY_PASS"},
                )
            else:
                n_used = create_notification_in_tx(
                    conn,
                    user_id=user_id,
                    notif_type="QR_USED",
                    title="Quét thẻ qua cổng thành công",
                    message=f"Đã trừ {format_vnd(fare)} cho lượt đi mã {usage_tx_code}. Số dư còn {format_vnd(balance_after)}.",
                    metadata={"transaction_code": usage_tx_code, "amount": fare, "balance_after": balance_after},
                )
            if n_used:
                post_commit_user_events.append((user_id, "notification", n_used))

            if remaining_pass is None:
                if balance_after < fare:
                    n_empty = create_notification_in_tx(
                        conn,
                        user_id=user_id,
                        notif_type="INSUFFICIENT_BALANCE",
                        title="Số dư không đủ — Mã QR đã tạm khóa",
                        message=(
                            f"Số dư hiện tại ({format_vnd(balance_after)}) dưới mức {format_vnd(fare)}. "
                            "Vui lòng nạp thêm tiền hoặc mua Vé Tháng để mở lại mã QR."
                        ),
                        metadata={"balance": balance_after, "required_fare": fare},
                    )
                    if n_empty:
                        post_commit_user_events.append((user_id, "notification", n_empty))
                elif balance_after < low_threshold:
                    n_low = create_notification_in_tx(
                        conn,
                        user_id=user_id,
                        notif_type="LOW_BALANCE",
                        title="Cảnh báo số dư thấp",
                        message=f"Số dư ví còn {format_vnd(balance_after)} (dưới {format_vnd(low_threshold)}). Nên nạp thêm sớm.",
                        metadata={"balance": balance_after},
                    )
                    if n_low:
                        post_commit_user_events.append((user_id, "notification", n_low))

            from backend.services.card_wallet_service import get_priority_labels_map

            labels_map = get_priority_labels_map(conn)
            u_plate = user["vehicle_plate"] if "vehicle_plate" in user.keys() else ""
            u_prio_status = user["priority_status"] if "priority_status" in user.keys() else "NONE"
            u_prio_type = (user["priority_type"] if "priority_type" in user.keys() else "NONE").upper()
            u_prio_label = labels_map.get(u_prio_type, u_prio_type) if (u_prio_status == "APPROVED" and u_prio_type != "NONE") else None

            amt_fmt = "0 VNĐ (Vé Tháng)" if payment_method == "MONTHLY_PASS" else f"-{format_vnd(effective_amount)}"
            result_payload = {
                "status": "SUCCESS",
                "idempotent_replay": False,
                "payment_method": payment_method,
                "pass_name": active_pass["plan_name"] if active_pass else None,
                "pass_code": active_pass["pass_code"] if active_pass else None,
                "transaction_code": usage_tx_code,
                "user_id": user_id,
                "user_name": user["full_name"],
                "username": user["username"],
                "vehicle_plate": u_plate,
                "priority_label": u_prio_label,
                "card_number": card_number,
                "card_status_after": new_card_status,
                "amount": effective_amount,
                "amount_formatted": amt_fmt,
                "balance_before": balance_before,
                "balance_before_formatted": format_vnd(balance_before),
                "balance_after": balance_after,
                "balance_after_formatted": format_vnd(balance_after),
                "scanned_at": now_iso,
                "admin_name": admin["full_name"],
                "qr_reissued": can_reissue_next,
                "qr_consumed": True,
                "used_token_id": int(qr_row["id"]),
            }

            post_commit_user_events.append(
                (
                    user_id,
                    "card_scanned",
                    {
                        "transaction_code": usage_tx_code,
                        "ticket_mode": qr_ticket_mode,
                        "used_token_id": int(qr_row["id"]),
                        "qr_consumed": True,
                        "payment_method": payment_method,
                        "amount": effective_amount,
                        "amount_formatted": amt_fmt,
                        "balance_before": balance_before,
                        "balance_after": balance_after,
                        "balance_formatted": format_vnd(balance_after),
                        "card_status": new_card_status,
                        "next_qr": None,
                        "scanned_at": now_iso,
                    },
                )
            )
            post_commit_admin_event = result_payload

    if rejected is not None:
        realtime_broker.publish_to_admins(
            "scan_completed",
            {"status": "FAILED", "error_code": rejected.code, "message": rejected.message},
        )
        raise rejected

    for uid, ev_name, ev_data in post_commit_user_events:
        emit_user_realtime_update(uid, ev_name, ev_data)
    if post_commit_admin_event:
        realtime_broker.publish_to_admins("scan_completed", post_commit_admin_event)

    return result_payload
