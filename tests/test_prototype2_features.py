"""Comprehensive Prototype 2 Test Suite:
1. Monthly Pass subscription, 0 VND gate scan priority, card eligibility with 0 VND wallet balance,
   extension stacking, max_trips enforcement, and auto-renewal on expiry.
2. Automated Bank Account Statement Reconciliation (CSV/JSON import + SePay/Casso live API polling)
   running safely in parallel with Manual Admin Top-up Approval.
"""

from __future__ import annotations

import json
import urllib.request
from unittest.mock import MagicMock, patch

from backend.database import atomic_transaction
from tests.test_full_system import login_admin, register_and_login_user


def test_p2_01_monthly_pass_keeps_qr_active_at_zero_balance_and_scans_for_0_vnd(app):
    _, u_token, _, _ = register_and_login_user(app, "commuter_01", "commuter01@example.com", "Lê Hoàng Phúc")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {u_token}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # 1. Fund exact 100.000 VND
    ord_100k = client.post("/api/topups", headers=u_auth, json={"amount": 100000}).get_json()["data"]
    client.post(
        f"/api/admin/topups/{ord_100k['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "STMT-P2-100K"},
    )

    # 2. Purchase 100.000 VND Standard Monthly Pass -> Wallet balance drops to 0 VND!
    plans = client.get("/api/passes/plans").get_json()["data"]["plans"]
    std_plan = next(p for p in plans if p["code"] == "MONTHLY_STANDARD")
    assert std_plan["price"] == 100000

    buy_res = client.post(
        "/api/passes/purchase",
        headers=u_auth,
        json={"plan_id": std_plan["id"], "auto_renew": False},
    )
    assert buy_res.status_code == 201
    buy_data = buy_res.get_json()["data"]
    assert buy_data["balance_after"] == 0
    assert buy_data["card_status"] == "ACTIVE"  # Still ACTIVE despite 0 VND wallet!

    # 3. Issue Dynamic QR & scan 3 times -> 0 VND deducted each time, QR rotates cleanly!
    for expected_trip_num in (1, 2, 3):
        qr = client.post("/api/qr/issue", headers=u_auth)
        assert qr.status_code == 200
        tok = qr.get_json()["data"]["qr_token"]

        scan = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": tok})
        assert scan.status_code == 200
        s_data = scan.get_json()["data"]
        assert s_data["payment_method"] == "MONTHLY_PASS"
        assert s_data["amount"] == 0
        assert s_data["balance_before"] == 0
        assert s_data["balance_after"] == 0
        assert s_data["qr_reissued"] is True

        # Old token is still strictly single-use!
        reuse = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": tok})
        assert reuse.status_code == 409

        my_pass = client.get("/api/passes/my", headers=u_auth).get_json()["data"]["active_pass"]
        assert my_pass["trips_used"] == expected_trip_num


def test_p2_02_monthly_pass_stacking_auto_renew_and_expiry_lock(app):
    _, u_token, _, _ = register_and_login_user(app, "commuter_02", "commuter02@example.com", "Võ Minh Tâm")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {u_token}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # Fund 90.000 VND
    ord_90k = client.post("/api/topups", headers=u_auth, json={"amount": 90000}).get_json()["data"]
    client.post(
        f"/api/admin/topups/{ord_90k['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "STMT-P2-90K"},
    )

    plans = client.get("/api/passes/plans").get_json()["data"]["plans"]
    weekly = next(p for p in plans if p["code"] == "WEEKLY_COMMUTER")  # 30.000 VND / 7 days

    # Buy 1st 7-day pass (balance -> 60.000 VND) and 2nd stacked 7-day pass (balance -> 30.000 VND)
    p1 = client.post("/api/passes/purchase", headers=u_auth, json={"plan_id": weekly["id"]}).get_json()["data"]
    assert p1["is_extension"] is False
    p2 = client.post("/api/passes/purchase", headers=u_auth, json={"plan_id": weekly["id"]}).get_json()["data"]
    assert p2["is_extension"] is True
    assert p2["pass"]["starts_at"] == p1["pass"]["expires_at"]

    # Test auto-renewal when pass expires and auto_renew=True
    with app.app_context():
        with atomic_transaction() as conn:
            conn.execute("DELETE FROM user_passes WHERE id = ?", (p2["pass"]["id"],))
            conn.execute(
                "UPDATE user_passes SET auto_renew = 1, expires_at = '2020-01-01T00:00:00.000000Z' WHERE id = ?",
                (p1["pass"]["id"],),
            )

    # Triggering /api/passes/my expires old pass and auto-renews using remaining 30.000 VND!
    overview = client.get("/api/passes/my", headers=u_auth).get_json()["data"]
    assert overview["active_pass"] is not None
    assert overview["active_pass"]["id"] != p1["pass"]["id"]
    bal_after_renew = client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"]
    assert bal_after_renew == 0

    # Now disable auto-renew and expire the renewed pass while wallet is 0 VND -> QR locks immediately!
    renewed_id = overview["active_pass"]["id"]
    client.post(f"/api/passes/{renewed_id}/auto-renew", headers=u_auth, json={"auto_renew": False})
    with app.app_context():
        with atomic_transaction() as conn:
            conn.execute(
                "UPDATE user_passes SET expires_at = '2020-01-01T00:00:00.000000Z' WHERE id = ?",
                (renewed_id,),
            )

    locked_qr = client.post("/api/qr/issue", headers=u_auth)
    assert locked_qr.status_code == 400
    assert locked_qr.get_json()["error"]["code"] == "INSUFFICIENT_BALANCE"


def test_p2_03_auto_bank_statement_reconciliation_csv_and_discrepancy_protection(app):
    _, tok_a, _, _ = register_and_login_user(app, "auto_user_a", "autoa@example.com", "Người Dùng A")
    _, tok_b, _, _ = register_and_login_user(app, "auto_user_b", "autob@example.com", "Người Dùng B")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    ord_a = client.post("/api/topups", headers={"Authorization": f"Bearer {tok_a}"}, json={"amount": 100000}).get_json()["data"]
    ord_b = client.post("/api/topups", headers={"Authorization": f"Bearer {tok_b}"}, json={"amount": 50000}).get_json()["data"]

    receiving_acc = ord_a["bank"]["account_number"]

    csv_statement = "\n".join(
        [
            "bank_tx_id,account_number,amount_in,description,tx_time",
            f"FT263310001,{receiving_acc},100000,MBVCB.88991.NGUYEN VAN A CK {ord_a['transfer_content']} NAP VI,2026-11-27T14:00:00Z",
            f"FT263310002,{receiving_acc},45000,CHUYEN THIEU TIEN {ord_b['transfer_content']},2026-11-27T14:01:00Z",
            f"FT263310003,9999999999,50000,SAI SO TAI KHOAN {ord_b['transfer_content']},2026-11-27T14:02:00Z",
            f"FT263310004,{receiving_acc},80000,KHACH QUEN GHI MA NOI DUNG,2026-11-27T14:03:00Z",
        ]
    )

    imp_res = client.post(
        "/api/admin/reconciliation/import",
        headers=adm_auth,
        json={"content": csv_statement, "format": "csv"},
    )
    assert imp_res.status_code == 200
    stats = imp_res.get_json()["data"]
    assert stats["auto_approved"] == 1
    assert stats["amount_mismatch"] == 1
    assert stats["account_mismatch"] == 1
    assert stats["unmatched"] == 1

    # User A got auto-credited 100.000 VND and card is ACTIVE!
    snap_a = client.get("/api/user/balance", headers={"Authorization": f"Bearer {tok_a}"}).get_json()["data"]
    assert snap_a["wallet"]["balance"] == 100000
    assert snap_a["card_status"] == "ACTIVE"

    # User B (transferred 45.000 instead of 50.000) was NOT auto-credited!
    snap_b = client.get("/api/user/balance", headers={"Authorization": f"Bearer {tok_b}"}).get_json()["data"]
    assert snap_b["wallet"]["balance"] == 0

    # Re-importing the exact same statement skips all duplicates (zero double-crediting!)
    imp_dup = client.post(
        "/api/admin/reconciliation/import",
        headers=adm_auth,
        json={"content": csv_statement, "format": "csv"},
    ).get_json()["data"]
    assert imp_dup["skipped_duplicates"] == 4
    assert imp_dup["auto_approved"] == 0
    assert client.get("/api/user/balance", headers={"Authorization": f"Bearer {tok_a}"}).get_json()["data"]["wallet"]["balance"] == 100000


def test_p2_04_parallel_manual_approval_and_auto_reconciliation_never_double_credit(app):
    _, tok_u, _, _ = register_and_login_user(app, "parallel_u", "par@example.com", "Trần Song Song")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # Order 1: Manually approved by Admin first!
    ord_manual = client.post("/api/topups", headers=u_auth, json={"amount": 60000}).get_json()["data"]
    client.post(
        f"/api/admin/topups/{ord_manual['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "MANUAL-REF-60K", "note": "Admin duyệt nhanh"},
    )
    assert client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 60000

    # Order 2: Pending 40.000 VND where customer forgot transfer code in bank memo
    ord_typo = client.post("/api/topups", headers=u_auth, json={"amount": 40000}).get_json()["data"]
    acc_num = ord_manual["bank"]["account_number"]

    # Bank statement arrives containing BOTH Order 1's transfer AND Order 2's code-less transfer
    json_statement = json.dumps(
        [
            {
                "bank_tx_id": "BANK-TX-FOR-ORD1",
                "account_number": acc_num,
                "amount_in": 60000,
                "description": f"IBFT {ord_manual['transfer_content']}",
            },
            {
                "bank_tx_id": "BANK-TX-TYPO-40K",
                "account_number": acc_num,
                "amount_in": 40000,
                "description": "TRAN SONG SONG NAP TIEN QUEN MA",
            },
        ]
    )
    rec = client.post(
        "/api/admin/reconciliation/import",
        headers=adm_auth,
        json={"content": json_statement, "format": "json"},
    ).get_json()["data"]

    assert rec["already_settled"] == 1
    assert rec["unmatched"] == 1
    assert rec["auto_approved"] == 0
    # Balance is STILL 60.000 VND (Order 1 was NOT credited a second time!)
    assert client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 60000

    # Now Admin manually links the UNMATCHED 40.000 VND bank statement entry to Order 2!
    overview = client.get("/api/admin/reconciliation?status=UNMATCHED", headers=adm_auth).get_json()["data"]
    unmatched_entry = overview["entries"][0]
    link_res = client.post(
        f"/api/admin/reconciliation/entries/{unmatched_entry['id']}/link",
        headers=adm_auth,
        json={"topup_id": ord_typo["id"]},
    )
    assert link_res.status_code == 200
    assert client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 100000


def test_p2_05_live_sepay_api_polling_and_user_auto_check_endpoint(app):
    _, tok_u, _, _ = register_and_login_user(app, "sepay_user", "sepay@example.com", "Ngô Thanh Tùng")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # Admin configures SEPAY_API token
    cfg_res = client.put(
        "/api/admin/reconciliation/settings",
        headers=adm_auth,
        json={
            "provider": "SEPAY_API",
            "api_url": "https://api.mockbank.local/transactions",
            "api_token": "sepay-live-secret-token-1234",
            "auto_reconcile_enabled": 1,
            "background_poll_enabled": 0,
            "poll_interval_seconds": 20,
            "strict_account_match": 1,
        },
    )
    assert cfg_res.status_code == 200
    assert cfg_res.get_json()["data"]["api_token_masked"].endswith("1234")

    order = client.post("/api/topups", headers=u_auth, json={"amount": 50000}).get_json()["data"]

    fake_sepay_response = json.dumps(
        {
            "status": 200,
            "transactions": [
                {
                    "id": "990011",
                    "reference_number": "VCB-AUTO-990011",
                    "account_number": order["bank"]["account_number"],
                    "amount_in": "50000",
                    "transaction_content": f"CHUYEN TIEN {order['transfer_content']}",
                    "transaction_date": "2026-11-27 14:10:00",
                }
            ],
        }
    ).encode("utf-8")

    mock_http_resp = MagicMock()
    mock_http_resp.read.return_value = fake_sepay_response
    mock_http_resp.__enter__.return_value = mock_http_resp
    mock_http_resp.__exit__.return_value = False

    with patch.object(urllib.request, "urlopen", return_value=mock_http_resp):
        # User clicks "Đối chiếu giao dịch ngân hàng tự động ngay" -> polls bank API & auto-approves!
        chk = client.post(f"/api/topups/{order['id']}/auto-check", headers=u_auth)
        assert chk.status_code == 200
        chk_data = chk.get_json()["data"]
        assert chk_data["live_bank_api_checked"] is True
        assert chk_data["status"] == "SUCCESS"

    bal = client.get("/api/user/balance", headers=u_auth).get_json()["data"]
    assert bal["wallet"]["balance"] == 50000
    assert bal["card_status"] == "ACTIVE"


def test_p2_06_admin_custom_pass_plan_with_max_trips_cap(app):
    _, tok_u, _, _ = register_and_login_user(app, "capped_pass", "cap@example.com", "Đỗ Hải Đăng")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # Admin creates a 2-trip promo pass costing 10.000 VND
    plan_res = client.post(
        "/api/admin/pass-plans",
        headers=adm_auth,
        json={
            "code": "PROMO_2_TRIPS",
            "name": "Gói Thử Nghiệm 2 Lượt",
            "badge_text": "2 LƯỢT",
            "price": 10000,
            "duration_days": 7,
            "max_trips": 2,
            "is_active": 1,
            "description": "Đi 2 lượt miễn phí qua cổng",
        },
    )
    assert plan_res.status_code == 200
    promo_plan = plan_res.get_json()["data"]["plan"]

    # Fund exact 10.000 VND & buy promo pass -> wallet balance = 0 VND
    ord_10k = client.post("/api/topups", headers=u_auth, json={"amount": 10000}).get_json()["data"]
    client.post(f"/api/admin/topups/{ord_10k['id']}/confirm", headers=adm_auth, json={"bank_reference": "PROMO-10K"})
    client.post("/api/passes/purchase", headers=u_auth, json={"plan_id": promo_plan["id"]})

    # Trip 1 -> 0 VND, pass still has 1 trip left -> qr_reissued = True
    t1 = client.post("/api/qr/issue", headers=u_auth).get_json()["data"]["qr_token"]
    s1 = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": t1}).get_json()["data"]
    assert s1["payment_method"] == "MONTHLY_PASS"
    assert s1["qr_reissued"] is True

    # Trip 2 -> 0 VND, max_trips (2) reached & wallet is 0 VND -> pass expires & card locks QR!
    t2 = client.post("/api/qr/issue", headers=u_auth).get_json()["data"]["qr_token"]
    s2 = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": t2}).get_json()["data"]
    assert s2["payment_method"] == "MONTHLY_PASS"
    assert s2["card_status_after"] == "INSUFFICIENT_BALANCE"
    assert s2["qr_reissued"] is False



def test_p2_07_split_single_vs_monthly_qr_tabs_home_pass_topup_dual_channels_and_admin_badges(app):
    _, tok_u, _, _ = register_and_login_user(app, "split_tester", "split@example.com", "Hoàng Tách Biệt")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # 1. With 0 VND & no Monthly Pass, BOTH explicit SINGLE and MONTHLY QR tabs reject cleanly
    r_single_empty = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"})
    assert r_single_empty.status_code == 400
    assert r_single_empty.get_json()["error"]["code"] == "INSUFFICIENT_BALANCE"

    r_monthly_empty = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "MONTHLY"})
    assert r_monthly_empty.status_code == 400
    assert r_monthly_empty.get_json()["error"]["code"] == "NO_ACTIVE_PASS"

    # 2. Direct Monthly Pass AUTO Top-up (from Home Page module: purpose='MONTHLY_PASS', topup_channel='AUTO')
    plans = client.get("/api/passes/plans").get_json()["data"]["plans"]
    weekly_plan = next(p for p in plans if p["code"] == "WEEKLY_COMMUTER")  # 30.000 VND

    auto_pass_order = client.post(
        "/api/topups",
        headers=u_auth,
        json={
            "topup_channel": "AUTO",
            "purpose": "MONTHLY_PASS",
            "target_plan_id": weekly_plan["id"],
        },
    ).get_json()["data"]
    assert auto_pass_order["amount"] == 30000
    assert auto_pass_order["topup_channel"] == "AUTO"
    assert auto_pass_order["purpose"] == "MONTHLY_PASS"

    # Settle via Auto Bank Statement Reconciliation -> Auto-activates Monthly Pass AND marks TỰ ĐỘNG!
    acc_num = auto_pass_order["bank"]["account_number"]
    csv_auto = f"bank_tx_id,account_number,amount_in,description\nFT-AUTO-PASS-01,{acc_num},30000,CK {auto_pass_order['transfer_content']}"
    imp = client.post(
        "/api/admin/reconciliation/import",
        headers=adm_auth,
        json={"content": csv_auto, "format": "csv"},
    ).get_json()["data"]
    assert imp["auto_approved"] == 1

    # Verify Monthly Pass is now ACTIVE while Wallet Balance is 0 VND (spent on pass):
    # - MONTHLY tab issues QR & scans for 0 VND!
    # - SINGLE tab STILL rejects because Wallet Balance is 0 VND (< 4.000 VND)!
    m_qr = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "MONTHLY"})
    assert m_qr.status_code == 200
    assert m_qr.get_json()["data"]["ticket_mode"] == "MONTHLY"

    s_qr_still_empty = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"})
    assert s_qr_still_empty.status_code == 400

    # 3. Create a MANUAL Top-up Request (Cash at counter: topup_channel='MANUAL', 20.000 VND for Wallet)
    manual_order = client.post(
        "/api/topups",
        headers=u_auth,
        json={
            "topup_channel": "MANUAL",
            "payment_method_detail": "CASH_COUNTER",
            "purpose": "WALLET",
            "amount": 20000,
            "note": "Nộp tiền mặt tại Quầy Bến Thành #BL999",
        },
    ).get_json()["data"]
    assert manual_order["topup_channel"] == "MANUAL"
    assert manual_order["status"] == "PROCESSING"
    assert manual_order["qr"] is None  # Manual request has no auto bank QR

    # Even if bank statement has that code, MANUAL channel is NOT auto-approved by bank reconciler!
    csv_try = f"bank_tx_id,account_number,amount_in,description\nFT-TRY-MANUAL,{acc_num},20000,{manual_order['transfer_content']}"
    imp_manual = client.post(
        "/api/admin/reconciliation/import",
        headers=adm_auth,
        json={"content": csv_try, "format": "csv"},
    ).get_json()["data"]
    assert imp_manual["auto_approved"] == 0

    # Admin manually approves the cash request -> marks THỦ CÔNG ('MANUAL')!
    adm_conf = client.post(
        f"/api/admin/topups/{manual_order['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "CASH-RECEIPT-BL999", "note": "Đã thu tiền mặt tại quầy"},
    ).get_json()["data"]
    assert adm_conf["approval_mode"] == "MANUAL"
    assert adm_conf["approval_badge_text"] == "THỦ CÔNG"

    # Now BOTH SINGLE QR (Wallet = 20.000 VND -> -4.000 VND) and MONTHLY QR (Pass -> 0 VND) work independently!
    s_tok = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"}).get_json()["data"]["qr_token"]
    m_tok = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "MONTHLY"}).get_json()["data"]["qr_token"]

    scan_single = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": s_tok}).get_json()["data"]
    assert scan_single["payment_method"] == "WALLET"
    assert scan_single["amount"] == 4000
    assert scan_single["balance_after"] == 16000

    scan_monthly = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": m_tok}).get_json()["data"]
    assert scan_monthly["payment_method"] == "MONTHLY_PASS"
    assert scan_monthly["amount"] == 0
    assert scan_monthly["balance_after"] == 16000

    # 4. Verify Admin Transactions endpoint marks TỰ ĐỘNG vs THỦ CÔNG and filters accurately!
    auto_txs = client.get("/api/admin/transactions?user=split_tester&approval_mode=AUTO", headers=adm_auth).get_json()["data"]["transactions"]
    manual_txs = client.get("/api/admin/transactions?user=split_tester&approval_mode=MANUAL", headers=adm_auth).get_json()["data"]["transactions"]

    assert len(auto_txs) >= 2
    assert all(t["approval_badge_text"] == "TỰ ĐỘNG" for t in auto_txs)
    assert len(manual_txs) == 1
    assert manual_txs[0]["approval_badge_text"] == "THỦ CÔNG"
    assert manual_txs[0]["amount"] == 20000


def test_p2_08_vehicle_plate_mandatory_priority_proof_upload_and_student_pass_gate(app):
    _, tok_u, _, _ = register_and_login_user(app, "sv_bk_2026", "svbk@example.com", "Nguyễn Minh Khôi")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # 1. Update personal profile with Vehicle License Plate (Biển số xe)
    prof_res = client.put(
        "/api/user/profile",
        headers=u_auth,
        json={"full_name": "Nguyễn Minh Khôi", "phone": "0912345678", "vehicle_plate": "59-x3 686.88"},
    )
    assert prof_res.status_code == 200
    assert prof_res.get_json()["data"]["user"]["vehicle_plate"] == "59-X3 686.88"

    # Admin can search user directly by license plate
    adm_search = client.get("/api/admin/users?search=59-X3", headers=adm_auth).get_json()["data"]["users"]
    assert len(adm_search) == 1
    assert adm_search[0]["vehicle_plate"] == "59-X3 686.88"

    # 2. Student Discount Monthly Pass (MONTHLY_STUDENT) is HIDDEN from normal user in ALL user endpoints
    adm_plans = client.get("/api/admin/pass-plans", headers=adm_auth).get_json()["data"]["plans"]
    student_plan = next(p for p in adm_plans if p["code"] == "MONTHLY_STUDENT")
    assert student_plan["requires_priority"] == 1
    assert student_plan["price"] == 60000

    public_codes = {p["code"] for p in client.get("/api/passes/plans", headers=u_auth).get_json()["data"]["plans"]}
    my_pass_codes = {p["code"] for p in client.get("/api/passes/my", headers=u_auth).get_json()["data"]["plans"]}
    dash_codes = {p["code"] for p in client.get("/api/user/dashboard", headers=u_auth).get_json()["data"]["pass_plans"]}
    assert "MONTHLY_STUDENT" not in public_codes
    assert "MONTHLY_STUDENT" not in my_pass_codes
    assert "MONTHLY_STUDENT" not in dash_codes

    # Fund wallet 60.000 VND so balance is NOT the blocker — priority gate MUST block purchase & top-up!
    ord_60k = client.post("/api/topups", headers=u_auth, json={"amount": 60000}).get_json()["data"]
    client.post(
        f"/api/admin/topups/{ord_60k['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "STMT-SV-60K"},
    )

    blocked_buy = client.post("/api/passes/purchase", headers=u_auth, json={"plan_id": student_plan["id"]})
    assert blocked_buy.status_code == 403
    assert blocked_buy.get_json()["error"]["code"] == "PRIORITY_REQUIRED"

    blocked_topup = client.post(
        "/api/topups",
        headers=u_auth,
        json={"topup_channel": "AUTO", "purpose": "MONTHLY_PASS", "target_plan_id": student_plan["id"]},
    )
    assert blocked_topup.status_code == 403
    assert blocked_topup.get_json()["error"]["code"] == "PRIORITY_REQUIRED"

    # 3. Priority Registration REQUIRES proof image upload (Thẻ sinh viên / Portal screenshot)
    missing_proof = client.post(
        "/api/user/priority",
        headers=u_auth,
        json={
            "priority_type": "STUDENT",
            "id_card_code": "22115678",
            "organization_name": "ĐH Bách Khoa TP.HCM",
            "proof_note": "Sinh viên chính quy K22",
        },
    )
    assert missing_proof.status_code == 400
    assert missing_proof.get_json()["error"]["code"] == "PROOF_IMAGE_REQUIRED"

    fake_png_data_uri = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    submit_ok = client.post(
        "/api/user/priority",
        headers=u_auth,
        json={
            "priority_type": "STUDENT",
            "id_card_code": "22115678",
            "organization_name": "ĐH Bách Khoa TP.HCM",
            "proof_note": "Ảnh chụp thẻ sinh viên & portal BK",
            "proof_image_data": fake_png_data_uri,
        },
    )
    assert submit_ok.status_code == 201
    prio_req_id = submit_ok.get_json()["data"]["id"]

    # While still PENDING (unapproved), MONTHLY_STUDENT MUST remain hidden and locked!
    pending_codes = {p["code"] for p in client.get("/api/passes/my", headers=u_auth).get_json()["data"]["plans"]}
    assert "MONTHLY_STUDENT" not in pending_codes
    still_blocked = client.post("/api/passes/purchase", headers=u_auth, json={"plan_id": student_plan["id"]})
    assert still_blocked.status_code == 403

    # 4. Admin inspects proof image & approves Priority Request -> unlocks MONTHLY_STUDENT!
    adm_reqs = client.get("/api/admin/priority-requests?status=PENDING", headers=adm_auth).get_json()["data"]["priority_requests"]
    target_req = next(r for r in adm_reqs if r["id"] == prio_req_id)
    assert target_req["proof_image_data"].startswith("data:image/png;base64,")
    assert target_req["vehicle_plate"] == "59-X3 686.88"

    rev_res = client.post(
        f"/api/admin/priority-requests/{prio_req_id}/review",
        headers=adm_auth,
        json={"action": "APPROVE", "admin_note": "Thẻ sinh viên hợp lệ"},
    )
    assert rev_res.status_code == 200
    assert rev_res.get_json()["data"]["status"] == "APPROVED"

    unlocked_codes = {p["code"] for p in client.get("/api/passes/my", headers=u_auth).get_json()["data"]["plans"]}
    assert "MONTHLY_STUDENT" in unlocked_codes

    # 5. Approved Student purchases MONTHLY_STUDENT (60.000 VND) and scans through Gate -> shows plate & priority!
    buy_sv = client.post("/api/passes/purchase", headers=u_auth, json={"plan_id": student_plan["id"]})
    assert buy_sv.status_code == 201
    assert buy_sv.get_json()["data"]["balance_after"] == 0

    m_tok = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "MONTHLY"}).get_json()["data"]["qr_token"]
    scan_res = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": m_tok}).get_json()["data"]
    assert scan_res["payment_method"] == "MONTHLY_PASS"
    assert scan_res["amount"] == 0
    assert scan_res["vehicle_plate"] == "59-X3 686.88"
    assert "Học sinh / Sinh viên" in scan_res["priority_label"]


def test_p2_09_admin_ledger_export_csv_and_xlsx_and_clean_ui_labels(app):
    import io
    import zipfile

    u_client, tok_u, _, _ = register_and_login_user(app, "export_tester", "exp@example.com", "Phạm Xuất File")
    adm_client, adm_token, _, _ = login_admin(app)
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # Generate 1 MANUAL top-up (50.000 VND) + 1 AUTO usage scan (-4.000 VND)
    ord_50k = u_client.post("/api/topups", headers=u_auth, json={"amount": 50000}).get_json()["data"]
    adm_client.post(
        f"/api/admin/topups/{ord_50k['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "STMT-EXP-50K", "note": "Khớp sao kê"},
    )
    qr_tok = u_client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"}).get_json()["data"]["qr_token"]
    adm_client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr_tok})

    # 1. Non-admin is strictly blocked from exporting ledger
    forbidden = u_client.get("/api/admin/transactions/export?format=csv", headers=u_auth)
    assert forbidden.status_code == 403

    # 2. Invalid format returns 400
    bad_fmt = adm_client.get("/api/admin/transactions/export?format=pdf", headers=adm_auth)
    assert bad_fmt.status_code == 400
    assert bad_fmt.get_json()["error"]["code"] == "INVALID_FORMAT"

    # 3. Export CSV (UTF-8 BOM) with user filter
    csv_res = adm_client.get("/api/admin/transactions/export?format=csv&user=export_tester", headers=adm_auth)
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.content_type
    assert ".csv" in csv_res.headers.get("Content-Disposition", "")
    assert csv_res.data.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel Vietnamese support
    csv_text = csv_res.data.decode("utf-8-sig")
    assert "Mã giao dịch" in csv_text
    assert "Phạm Xuất File" in csv_text
    assert "THỦ CÔNG" in csv_text
    assert "TỰ ĐỘNG" in csv_text
    assert "50000" in csv_text and "-4000" in csv_text

    # Filtered export (MANUAL only -> must exclude AUTO usage row)
    csv_manual = adm_client.get(
        "/api/admin/transactions/export?format=csv&user=export_tester&approval_mode=MANUAL",
        headers=adm_auth,
    ).data.decode("utf-8-sig")
    assert "THỦ CÔNG" in csv_manual
    assert "USAGE" not in csv_manual

    # 4. Export genuine OpenXML XLSX archive
    xlsx_res = adm_client.get("/api/admin/transactions/export?format=xlsx&user=export_tester", headers=adm_auth)
    assert xlsx_res.status_code == 200
    assert "spreadsheetml.sheet" in xlsx_res.content_type
    assert ".xlsx" in xlsx_res.headers.get("Content-Disposition", "")
    with zipfile.ZipFile(io.BytesIO(xlsx_res.data), "r") as zf:
        names = set(zf.namelist())
        assert {"[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml", "xl/worksheets/sheet1.xml"}.issubset(names)
        sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "Phạm Xuất File" in sheet_xml
        assert "THỦ CÔNG" in sheet_xml
        assert "TỰ ĐỘNG" in sheet_xml
        assert "<v>50000</v>" in sheet_xml
        assert "<v>-4000</v>" in sheet_xml

    # 5. Verify clean UI labels & removed emojis in Admin Ledger and User Home Pass Card
    user_html = u_client.get("/app").get_data(as_text=True)
    assert "Nạp &amp; Gia Hạn Vé Tháng" in user_html
    assert "Top-up &amp; Gia Hạn Vé Tháng" not in user_html
    assert "(Bank QR)" not in user_html
    assert "Request Nạp Thủ Công" not in user_html
    assert "&#128179;" not in user_html

    admin_html = adm_client.get("/admin").get_data(as_text=True)
    admin_js = adm_client.get("/static/js/admin_app.js").get_data(as_text=True)
    assert "btn-export-tx-csv" in admin_html and "btn-export-tx-xlsx" in admin_html
    assert "&#9889; TỰ ĐỘNG" not in admin_html and "&#9997; THỦ CÔNG" not in admin_html
    assert "&#9889; TỰ ĐỘNG" not in admin_js and "&#9997; THỦ CÔNG" not in admin_js


def test_p2_10_sepay_v2_base_url_normalization_decimal_amounts_and_native_webhook(app):
    u_client, tok_u, _, _ = register_and_login_user(app, "sepay_v2_u", "sepayv2@example.com", "Lưu Minh Thắng")
    adm_client, adm_token, _, _ = login_admin(app)
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # 1. Admin enters bare SePay v2 base URL 'https://userapi.sepay.vn/v2' -> auto-normalized to /v2/transactions!
    cfg_saved = adm_client.put(
        "/api/admin/reconciliation/settings",
        headers=adm_auth,
        json={
            "provider": "SEPAY_API",
            "api_url": "https://userapi.sepay.vn/v2",
            "api_token": "sepay-v2-live-key-64chars-abcdef123456",
            "auto_reconcile_enabled": 1,
            "background_poll_enabled": 1,
            "poll_interval_seconds": 20,
            "strict_account_match": 1,
        },
    ).get_json()["data"]
    assert cfg_saved["api_url"] == "https://userapi.sepay.vn/v2/transactions?per_page=50"

    # 2. Test SePay API v2 polling (`data: [...]`) AND decimal ".00" amount parsing!
    order_poll = u_client.post("/api/topups", headers=u_auth, json={"amount": 50000}).get_json()["data"]
    acc_num = order_poll["bank"]["account_number"]

    sepay_v2_payload = json.dumps(
        {
            "status": "success",
            "data": [
                {
                    "id": "uuid-tx-001",
                    "transaction_date": "2026-11-27 20:45:00",
                    "account_number": acc_num,
                    "va": None,
                    "transfer_type": "in",
                    "amount_in": "50000.00",
                    "amount_out": 0,
                    "transaction_content": f"MBVCB CK {order_poll['transfer_content']}",
                    "reference_number": "FT26331999888",
                    "code": order_poll["transfer_content"],
                },
                {
                    "id": "uuid-tx-out-002",
                    "transaction_date": "2026-11-27 20:46:00",
                    "account_number": acc_num,
                    "transfer_type": "out",
                    "amount_in": 0,
                    "amount_out": 20000,
                    "transaction_content": "RUT TIEN",
                    "reference_number": "FT26331999889",
                },
            ],
        }
    ).encode("utf-8")

    mock_resp = MagicMock()
    mock_resp.read.return_value = sepay_v2_payload
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False

    with patch.object(urllib.request, "urlopen", return_value=mock_resp):
        sync_res = adm_client.post("/api/admin/reconciliation/sync-now", headers=adm_auth)
        assert sync_res.status_code == 200
        assert sync_res.get_json()["data"]["auto_approved"] == 1
        assert sync_res.get_json()["data"]["skipped_non_credit"] == 1

    assert u_client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 50000

    # 3. Test Native SePay Webhook (`POST /api/webhooks/sepay` with `Authorization: Apikey <token>`)
    order_wh = u_client.post("/api/topups", headers=u_auth, json={"amount": 30000}).get_json()["data"]

    bad_wh = u_client.post(
        "/api/webhooks/sepay",
        headers={"Authorization": "Apikey wrong-key"},
        json={"id": 99112, "transferType": "in", "transferAmount": 30000, "content": order_wh["transfer_content"]},
    )
    assert bad_wh.status_code == 401

    good_wh = u_client.post(
        "/api/webhooks/sepay",
        headers={"Authorization": "Apikey sepay-v2-live-key-64chars-abcdef123456"},
        json={
            "id": 99112,
            "gateway": "MBBank",
            "transactionDate": "2026-11-27 20:48:00",
            "accountNumber": acc_num,
            "subAccount": "",
            "code": order_wh["transfer_content"],
            "content": f"NGUYEN VAN A {order_wh['transfer_content']}",
            "transferType": "in",
            "transferAmount": 30000,
            "referenceCode": "FT26331777666",
        },
    )
    assert good_wh.status_code == 200
    wh_json = good_wh.get_json()
    assert wh_json["success"] is True
    assert wh_json["data"]["auto_approved"] == 1
    assert u_client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 80000


def test_p2_11_dynamic_priority_categories_mutual_plan_hiding_and_user_csv_bulk_update(app):
    u_norm_client, tok_norm, _, _ = register_and_login_user(app, "u_normal", "unorm@example.com", "Người Dùng Thường")
    u_hssv_client, tok_hssv, _, _ = register_and_login_user(app, "u_hssv", "uhssv@example.com", "Sinh Viên Bách Khoa")
    u_staff_client, tok_staff, _, _ = register_and_login_user(app, "u_staff", "ustaff@example.com", "Nhân Viên Nội Bộ")
    adm_client, adm_token, _, _ = login_admin(app)

    norm_auth = {"Authorization": f"Bearer {tok_norm}"}
    hssv_auth = {"Authorization": f"Bearer {tok_hssv}"}
    staff_auth = {"Authorization": f"Bearer {tok_staff}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # 1. Verify User priority options ONLY contain STUDENT (HSSV) & STAFF; SENIOR/DISABLED/CONTRIBUTOR removed!
    prio_info = u_norm_client.get("/api/user/priority", headers=norm_auth).get_json()["data"]
    cat_codes = [c["code"] for c in prio_info["categories"]]
    assert cat_codes == ["STUDENT", "STAFF"]

    app_html = u_norm_client.get("/app").get_data(as_text=True)
    assert 'value="SENIOR"' not in app_html
    assert 'value="DISABLED"' not in app_html
    assert 'value="CONTRIBUTOR"' not in app_html

    fake_img = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    rejected_old = u_norm_client.post(
        "/api/user/priority",
        headers=norm_auth,
        json={
            "priority_type": "SENIOR",
            "id_card_code": "CCCD123456",
            "organization_name": "Phường 1",
            "proof_image_data": fake_img,
        },
    )
    assert rejected_old.status_code == 400
    assert rejected_old.get_json()["error"]["code"] == "INVALID_PRIORITY_TYPE"

    # 2. Export Users CSV & Bulk Update u_hssv -> STUDENT and u_staff -> STAFF via CSV!
    exp_csv = adm_client.get("/api/admin/users/export", headers=adm_auth)
    assert exp_csv.status_code == 200
    assert exp_csv.data.startswith(b"\xef\xbb\xbf")
    csv_lines = exp_csv.data.decode("utf-8-sig").splitlines()
    assert "username,full_name,email" in csv_lines[0]

    bulk_csv = (
        "username,priority_type,priority_card_code,priority_org\n"
        "u_hssv,HSSV,SV2026999,ĐH Bách Khoa\n"
        "u_staff,STAFF,NV2026001,Khối Vận Hành\n"
    )
    bulk_res = adm_client.post(
        "/api/admin/users/bulk-priority-csv",
        headers=adm_auth,
        json={"content": bulk_csv},
    )
    assert bulk_res.status_code == 200
    b_data = bulk_res.get_json()["data"]
    assert b_data["updated_count"] == 2
    assert b_data["error_count"] == 0

    # 3. Verify STRICT Mutual Plan Visibility & Backend Purchase Protection across Normal / HSSV / STAFF!
    all_admin_plans = {
        p["code"]: p for p in adm_client.get("/api/admin/pass-plans", headers=adm_auth).get_json()["data"]["plans"]
    }
    assert {"MONTHLY_STANDARD", "MONTHLY_STUDENT", "STAFF_UNLIMITED", "WEEKLY_COMMUTER"}.issubset(all_admin_plans.keys())

    # 3a. Normal User: sees MONTHLY_STANDARD & WEEKLY_COMMUTER; hides MONTHLY_STUDENT & STAFF_UNLIMITED
    norm_codes = {p["code"] for p in u_norm_client.get("/api/passes/my", headers=norm_auth).get_json()["data"]["plans"]}
    assert "MONTHLY_STANDARD" in norm_codes
    assert "MONTHLY_STUDENT" not in norm_codes
    assert "STAFF_UNLIMITED" not in norm_codes

    # 3b. Approved HSSV (STUDENT):
    #     - HIDES MONTHLY_STANDARD (Vé Tháng Tiêu Chuẩn)
    #     - HIDES STAFF_UNLIMITED (Vé Năm Tiêu Chuẩn STAFF (365 Ngày))
    #     - SHOWS MONTHLY_STUDENT (Vé Tháng Ưu Đãi HSSV)
    hssv_codes = {p["code"] for p in u_hssv_client.get("/api/passes/my", headers=hssv_auth).get_json()["data"]["plans"]}
    assert "MONTHLY_STUDENT" in hssv_codes
    assert "MONTHLY_STANDARD" not in hssv_codes
    assert "STAFF_UNLIMITED" not in hssv_codes

    # Backend also blocks HSSV from buying MONTHLY_STANDARD or STAFF_UNLIMITED directly
    assert (
        u_hssv_client.post(
            "/api/passes/purchase",
            headers=hssv_auth,
            json={"plan_id": all_admin_plans["MONTHLY_STANDARD"]["id"]},
        ).status_code
        == 403
    )
    assert (
        u_hssv_client.post(
            "/api/passes/purchase",
            headers=hssv_auth,
            json={"plan_id": all_admin_plans["STAFF_UNLIMITED"]["id"]},
        ).status_code
        == 403
    )

    # 3c. Approved STAFF:
    #     - HIDES MONTHLY_STANDARD (Vé Tháng Tiêu Chuẩn)
    #     - HIDES MONTHLY_STUDENT (Vé Tháng Ưu Đãi HSSV)
    #     - SHOWS STAFF_UNLIMITED (Vé Năm Tiêu Chuẩn STAFF (365 Ngày))
    staff_codes = {p["code"] for p in u_staff_client.get("/api/passes/my", headers=staff_auth).get_json()["data"]["plans"]}
    assert "STAFF_UNLIMITED" in staff_codes
    assert "MONTHLY_STANDARD" not in staff_codes
    assert "MONTHLY_STUDENT" not in staff_codes

    assert (
        u_staff_client.post(
            "/api/passes/purchase",
            headers=staff_auth,
            json={"plan_id": all_admin_plans["MONTHLY_STUDENT"]["id"]},
        ).status_code
        == 403
    )

    # 4. Admin creates a brand-new Priority Category ('LECTURER') & assigns a dedicated Monthly Pass to it!
    new_cat = adm_client.post(
        "/api/admin/priority-categories",
        headers=adm_auth,
        json={
            "code": "LECTURER",
            "name": "Giảng viên thỉnh giảng",
            "description": "Thẻ giảng viên các trường đối tác",
            "is_active": 1,
            "user_selectable": 1,
        },
    )
    assert new_cat.status_code == 200

    lec_plan = adm_client.post(
        "/api/admin/pass-plans",
        headers=adm_auth,
        json={
            "code": "MONTHLY_LECTURER",
            "name": "Vé Tháng Giảng Viên (30 Ngày)",
            "badge_text": "ƯU ĐÃI GIẢNG VIÊN",
            "price": 45000,
            "duration_days": 30,
            "is_active": 1,
            "audience_mode": "PRIORITY_ONLY",
            "target_priority_types": ["LECTURER"],
            "description": "Dành riêng cho Giảng viên",
        },
    )
    assert lec_plan.status_code == 200

    # Assign u_normal -> LECTURER via CSV bulk update and verify MONTHLY_LECTURER unlocks exclusively!
    adm_client.post(
        "/api/admin/users/bulk-priority-csv",
        headers=adm_auth,
        json={"content": "username,priority_type\nu_normal,LECTURER\n"},
    )
    lec_codes = {p["code"] for p in u_norm_client.get("/api/passes/my", headers=norm_auth).get_json()["data"]["plans"]}
    assert "MONTHLY_LECTURER" in lec_codes
    assert "MONTHLY_STANDARD" not in lec_codes
    assert "MONTHLY_STUDENT" not in lec_codes
    assert "STAFF_UNLIMITED" not in lec_codes


def test_p2_12_qr_single_use_no_silent_auto_reissue_and_anti_passback_cooldown(app):
    _, tok_u, _, _ = register_and_login_user(app, "no_double_scan", "nodbl@example.com", "Trần Chống Quét Trùng")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # Enable real production 8-second anti-passback cooldown
    app.config["QR_SCAN_COOLDOWN_SECONDS"] = 8

    ord_20k = client.post("/api/topups", headers=u_auth, json={"amount": 20000}).get_json()["data"]
    client.post(
        f"/api/admin/topups/{ord_20k['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "STMT-NODBL-20K"},
    )

    # 1. User issues QR #1 -> Admin scans QR #1 -> deducts 4.000 VND (20.000 -> 16.000)
    qr1 = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"}).get_json()["data"]
    scan1 = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr1["qr_token"]})
    assert scan1.status_code == 200
    s1_data = scan1.get_json()["data"]
    assert s1_data["balance_after"] == 16000
    assert s1_data["qr_consumed"] is True

    # 2. NO unsolicited new ACTIVE QR token was silently created after scan!
    cur = client.get("/api/qr/current", headers=u_auth).get_json()["data"]
    assert cur["has_active_token"] is False
    assert cur["last_usage"]["qr_token_id"] == qr1["token_id"]

    # 3. Re-scanning QR #1 is STRICTLY rejected with 409 QR_ALREADY_USED and 0 VND deducted!
    rescan_same = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr1["qr_token"]})
    assert rescan_same.status_code == 409
    assert rescan_same.get_json()["error"]["code"] == "QR_ALREADY_USED"
    assert client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 16000

    # 4. Even if User immediately issues a brand-new QR #2 within 8s cooldown, backend blocks accidental double-charge!
    qr2 = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"}).get_json()["data"]
    scan_too_fast = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr2["qr_token"]})
    assert scan_too_fast.status_code == 429
    assert scan_too_fast.get_json()["error"]["code"] == "SCAN_COOLDOWN_ACTIVE"
    assert client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 16000

    # 5. Once the 8s cooldown passes, scanning QR #2 succeeds cleanly (16.000 -> 12.000)!
    with app.app_context():
        with atomic_transaction() as conn:
            conn.execute("UPDATE usage_transactions SET created_at = '2020-01-01T00:00:00.000000Z'")

    scan2_ok = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr2["qr_token"]})
    assert scan2_ok.status_code == 200
    assert scan2_ok.get_json()["data"]["balance_after"] == 12000


def test_p2_13_qr_auto_reset_5s_and_admin_duplicate_used_qr_details(app):
    _, tok_u, _, _ = register_and_login_user(app, "qr5s_user", "qr5s@example.com", "Lê Năm Giây")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # 1. Default system QR TTL is 5 seconds, and Admin can configure down to 5s (rejecting < 5s)
    settings_res = client.get("/api/admin/settings/system", headers=adm_auth)
    assert settings_res.status_code == 200
    assert settings_res.get_json()["data"]["settings"]["qr_ttl_seconds"] == 5

    bad_ttl = client.put(
        "/api/admin/settings/system",
        headers=adm_auth,
        json={"qr_ttl_seconds": 3},
    )
    assert bad_ttl.status_code == 400
    assert bad_ttl.get_json()["error"]["code"] == "INVALID_TTL"

    ok_ttl = client.put(
        "/api/admin/settings/system",
        headers=adm_auth,
        json={"qr_ttl_seconds": 5},
    )
    assert ok_ttl.status_code == 200

    # 2. Issued QR returns ttl_seconds == 5
    ord_12k = client.post("/api/topups", headers=u_auth, json={"amount": 12000}).get_json()["data"]
    client.post(
        f"/api/admin/topups/{ord_12k['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "STMT-QR5S-12K"},
    )
    qr1 = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"}).get_json()["data"]
    assert qr1["ttl_seconds"] == 5

    # 3. First scan succeeds -> second scan of SAME QR returns 409 QR_ALREADY_USED with rich duplicate details
    first_scan = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr1["qr_token"]})
    assert first_scan.status_code == 200
    tx_code = first_scan.get_json()["data"]["transaction_code"]

    dup_scan = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr1["qr_token"]})
    assert dup_scan.status_code == 409
    err_obj = dup_scan.get_json()["error"]
    assert err_obj["code"] == "QR_ALREADY_USED"
    assert err_obj["details"]["already_used"] is True
    assert err_obj["details"]["user_name"] == "Lê Năm Giây"
    assert err_obj["details"]["previous_transaction_code"] == tx_code
    assert err_obj["details"]["used_at"]
    assert client.get("/api/user/balance", headers=u_auth).get_json()["data"]["wallet"]["balance"] == 8000

    # 4. Verify Admin & User frontend assets include 5s auto-reset and explicit duplicate-used alert
    admin_js = client.get("/static/js/admin_app.js").get_data(as_text=True)
    assert "MÃ QR NÀY ĐÃ ĐƯỢC DÙNG!" in admin_js
    assert "usedTokens" in admin_js
    user_js = client.get("/static/js/user_app.js").get_data(as_text=True)
    assert "Tự động reset sau" in user_js
    assert "_localExpiresAtMs" in user_js


def test_p2_14_static_github_pages_bundle_integrity():
    from pathlib import Path
    import re
    from scripts.build_github_pages import build, DOCS_DIR

    build()
    expected_files = [
        DOCS_DIR / ".nojekyll",
        DOCS_DIR / "index.html",
        DOCS_DIR / "login" / "index.html",
        DOCS_DIR / "register" / "index.html",
        DOCS_DIR / "app" / "index.html",
        DOCS_DIR / "admin" / "index.html",
        DOCS_DIR / "manifest.json",
        DOCS_DIR / "sw.js",
        DOCS_DIR / "static" / "vendor" / "qrcode_svg.js",
        DOCS_DIR / "static" / "js" / "static_backend.js",
    ]
    for fp in expected_files:
        assert Path(fp).exists(), f"Missing static GitHub Pages file: {fp}"

    for html_path in [
        DOCS_DIR / "index.html",
        DOCS_DIR / "login" / "index.html",
        DOCS_DIR / "register" / "index.html",
        DOCS_DIR / "app" / "index.html",
        DOCS_DIR / "admin" / "index.html",
    ]:
        content = html_path.read_text(encoding="utf-8")
        assert "window.__VP_STATIC_SITE__ = true;" in content
        assert "static_backend.js" in content
        assert "qrcode_svg.js" in content
        assert not re.search(r'(?:href|src)="/', content), f"Root-relative asset found in {html_path}"


def test_p2_15_admin_scan_logs_filtering_and_csv_export_with_monthly_pass_and_failed_scans(app):
    _, tok_u, _, _ = register_and_login_user(app, "scanlog_user", "scanlog@example.com", "Phạm Nhật Ký")
    _, adm_token, _, _ = login_admin(app)
    client = app.test_client()
    u_auth = {"Authorization": f"Bearer {tok_u}"}
    adm_auth = {"Authorization": f"Bearer {adm_token}"}

    # Fund 40.000 VND -> buy Weekly Pass (30.000 VND) leaving 10.000 VND in wallet
    ord_40k = client.post("/api/topups", headers=u_auth, json={"amount": 40000}).get_json()["data"]
    client.post(
        f"/api/admin/topups/{ord_40k['id']}/confirm",
        headers=adm_auth,
        json={"bank_reference": "STMT-SCANLOG-40K"},
    )
    plans = client.get("/api/passes/my", headers=u_auth).get_json()["data"]["plans"]
    weekly_plan = next(p for p in plans if p["code"] == "WEEKLY_COMMUTER")
    client.post("/api/passes/purchase", headers=u_auth, json={"plan_id": weekly_plan["id"]})

    # 1. Scan #1: SINGLE ride (-4.000 VND from Wallet)
    qr_single = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "SINGLE"}).get_json()["data"]
    res_s1 = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr_single["qr_token"]})
    assert res_s1.status_code == 200

    # 2. Scan #2: Re-scan same SINGLE QR -> FAILED (QR_ALREADY_USED)
    res_fail = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr_single["qr_token"]})
    assert res_fail.status_code == 409

    # 3. Scan #3: MONTHLY_PASS ride (0 VND)
    qr_monthly = client.post("/api/qr/issue", headers=u_auth, json={"ticket_mode": "MONTHLY"}).get_json()["data"]
    res_mp = client.post("/api/qr/scan", headers=adm_auth, json={"qr_token": qr_monthly["qr_token"]})
    assert res_mp.status_code == 200
    assert res_mp.get_json()["data"]["amount"] == 0

    # 4. Query Admin Scan Logs API & verify KPI summary + category filters
    all_logs_res = client.get("/api/admin/scan-logs?user=scanlog_user", headers=adm_auth)
    assert all_logs_res.status_code == 200
    all_data = all_logs_res.get_json()["data"]
    assert all_data["summary"]["total_count"] == 3
    assert all_data["summary"]["wallet_success_count"] == 1
    assert all_data["summary"]["monthly_pass_count"] == 1
    assert all_data["summary"]["failed_count"] == 1

    mp_only = client.get("/api/admin/scan-logs?scan_type=MONTHLY_PASS&user=scanlog_user", headers=adm_auth).get_json()["data"]
    assert len(mp_only["scan_logs"]) == 1
    assert mp_only["scan_logs"][0]["scan_category"] == "MONTHLY_PASS"
    assert mp_only["scan_logs"][0]["amount_formatted"] == "0 VNĐ (Vé Tháng)"

    fail_only = client.get("/api/admin/scan-logs?scan_type=QR_ALREADY_USED&user=scanlog_user", headers=adm_auth).get_json()["data"]
    assert len(fail_only["scan_logs"]) == 1
    assert fail_only["scan_logs"][0]["status"] == "FAILED"

    # 5. Export Scan Logs CSV -> verify UTF-8 BOM, headers, 0 VND Monthly Pass row & FAILED row!
    csv_res = client.get("/api/admin/scan-logs/export?user=scanlog_user", headers=adm_auth)
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.headers["Content-Type"]
    assert "velopass_nhat_ky_cong_quet_" in csv_res.headers["Content-Disposition"]
    raw_bytes = csv_res.data
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel
    csv_text = raw_bytes.decode("utf-8-sig")
    assert "Phân loại lượt quét" in csv_text
    assert "Vé Tháng (0 VNĐ)" in csv_text
    assert "Quét lỗi (QR_ALREADY_USED)" in csv_text
    assert "Vé Lượt (Trừ ví)" in csv_text



