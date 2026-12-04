/* VeloPass Prototype 2 — Serverless Static Browser Backend Engine (GitHub Pages / github.io)
 * Activates ONLY when window.__VP_STATIC_SITE__ === true.
 * Provides:
 *   1. Persistent localStorage database seeded with Demo Users (Standard, HSSV, STAFF) & Super Admin
 *   2. Real-time cross-tab SSE polyfill via BroadcastChannel ("velopass_static_sse_v1")
 *   3. Cross-device self-contained 5-second Dynamic QR tokens (VPS1|...) scannable between Phone & Laptop webcam!
 *   4. Genuine EMVCo / Napas247 VietQR SVG generation + CSV Export/Bulk-Import + Full Admin & User APIs
 *   5. Quick 1-Click Demo Role Switcher pill for instant evaluation on github.io
 */
(() => {
  if (!window.__VP_STATIC_SITE__) return;

  const DB_KEY = "velopass_static_db_v2_12";
  const SESSION_KEY = "velopass_static_session_v2_12";
  const USED_CROSS_QR_KEY = "velopass_static_used_qrs_v2_12";
  const SIGN_SALT = "VP-PROTO2-GH-PAGES-2026-SIG";
  const bc = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("velopass_static_sse_v1") : null;

  // --- Base URL helper for GitHub Pages subpath (/Design-Thinking-prototype-2/) ---
  function computeStaticRoot() {
    if (window.__VP_STATIC_ROOT__) return window.__VP_STATIC_ROOT__;
    const p = window.location.pathname;
    const subRoutes = ["/app/", "/admin/", "/login/", "/register/", "/app", "/admin", "/login", "/register"];
    for (const sr of subRoutes) {
      if (p.endsWith(sr)) {
        const base = p.slice(0, p.length - sr.length);
        return (base || "") + "/";
      }
      const idxSr = sr.endsWith("/") ? sr + "index.html" : sr + "/index.html";
      if (p.endsWith(idxSr)) {
        const base = p.slice(0, p.length - idxSr.length);
        return (base || "") + "/";
      }
    }
    if (p.endsWith("/index.html")) return p.slice(0, p.length - "index.html".length);
    return p.endsWith("/") ? p : p + "/";
  }

  const STATIC_ROOT = computeStaticRoot();
  window.__VP_ROUTE_URL__ = function routeUrl(routePath) {
    const clean = String(routePath || "/").replace(/^\/+/, "");
    if (!clean || clean === "login") return STATIC_ROOT + "login/";
    if (clean === "register") return STATIC_ROOT + "register/";
    if (clean === "app") return STATIC_ROOT + "app/";
    if (clean === "admin") return STATIC_ROOT + "admin/";
    return STATIC_ROOT + clean;
  };

  // --- Formatting & Crypto Helpers ---
  function formatVND(amount) {
    const n = Math.trunc(Number(amount) || 0);
    const sign = n < 0 ? "-" : "";
    const grouped = Math.abs(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
    return `${sign}${grouped} VNĐ`;
  }

  function nowIso() {
    return new Date().toISOString();
  }

  function addDaysIso(baseIso, days) {
    const d = new Date(baseIso || Date.now());
    d.setDate(d.getDate() + Number(days));
    return d.toISOString();
  }

  function addSecondsIso(sec) {
    return new Date(Date.now() + Number(sec) * 1000).toISOString();
  }

  function randHex(len = 8) {
    const chars = "0123456789ABCDEF";
    let out = "";
    for (let i = 0; i < len; i++) out += chars[Math.floor(Math.random() * 16)];
    return out;
  }

  function txCode(prefix) {
    const d = new Date();
    const ymd =
      d.getFullYear().toString() +
      String(d.getMonth() + 1).padStart(2, "0") +
      String(d.getDate()).padStart(2, "0");
    return `${prefix}-${ymd}-${randHex(8)}`;
  }

  function fnvSign(str) {
    let h1 = 0x811c9dc5;
    let h2 = 0x01000193;
    const input = str + "|" + SIGN_SALT;
    for (let i = 0; i < input.length; i++) {
      const c = input.charCodeAt(i);
      h1 ^= c;
      h1 = Math.imul(h1, 0x01000193) >>> 0;
      h2 ^= c + (i & 0xff);
      h2 = Math.imul(h2, 0x85ebca6b) >>> 0;
    }
    return h1.toString(16).toUpperCase().padStart(8, "0") + h2.toString(16).toUpperCase().padStart(4, "0").slice(0, 2);
  }

  function asciiClean(str, maxLen = 22) {
    return String(str || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/g, "d")
      .replace(/Đ/g, "D")
      .replace(/[|]/g, " ")
      .trim()
      .slice(0, maxLen);
  }

  // --- EMVCo / Napas247 VietQR Payload Builder ---
  function tlv(tag, val) {
    const s = String(val);
    return tag + String(s.length).padStart(2, "0") + s;
  }

  function crc16Ccitt(data) {
    let crc = 0xffff;
    const bytes = new TextEncoder().encode(data);
    for (let i = 0; i < bytes.length; i++) {
      crc ^= bytes[i] << 8;
      for (let b = 0; b < 8; b++) {
        crc = crc & 0x8000 ? ((crc << 1) ^ 0x1021) & 0xffff : (crc << 1) & 0xffff;
      }
    }
    return crc.toString(16).toUpperCase().padStart(4, "0");
  }

  function buildVietQrPayload(bankBin, accNum, amount, content) {
    const cleanBin = String(bankBin || "970422").replace(/\D/g, "") || "970422";
    const cleanAcc = String(accNum || "0378791622").replace(/[^a-zA-Z0-9]/g, "");
    const benef = tlv("00", cleanBin) + tlv("01", cleanAcc);
    const merch = tlv("00", "A000000727") + tlv("01", benef) + tlv("02", "QRIBFTTA");
    const add = tlv("08", String(content || "").slice(0, 50));
    const body =
      tlv("00", "01") +
      tlv("01", "12") +
      tlv("38", merch) +
      tlv("53", "704") +
      tlv("54", String(Math.trunc(amount))) +
      tlv("58", "VN") +
      tlv("62", add) +
      "6304";
    return body + crc16Ccitt(body);
  }

  function makeQrSvgUri(payload) {
    if (window.VPQRGen && typeof window.VPQRGen.toSvgDataUri === "function") {
      return window.VPQRGen.toSvgDataUri(payload, 3);
    }
    return "";
  }

  // --- Initial Seeded Database ---
  function createSeedDb() {
    const now = nowIso();
    const passExp = addDaysIso(now, 28);
    return {
      seq: {
        user: 10,
        topup: 10,
        usage: 10,
        ledger: 10,
        qr: 100,
        pass: 10,
        plan: 10,
        pcat: 10,
        preq: 10,
        scan: 10,
        support: 10,
        audit: 10,
        notif: 10,
        reconcile: 10,
      },
      system_settings: {
        id: 1,
        fare_amount: 4000,
        qr_ttl_seconds: 5,
        low_balance_threshold: 20000,
        topup_min_amount: 4000,
        topup_max_amount: 10000000,
        topup_expiry_minutes: 30,
        notifications_enabled: 1,
        updated_at: now,
      },
      bank_settings: {
        id: 1,
        bank_name: "Ngân hàng TMCP Quân Đội (MB Bank)",
        bank_short_name: "MBBank",
        bank_bin: "970422",
        account_number: "0378791622",
        account_holder: "CONG TY TNHH VELOPASS TRANSIT",
        bank_qr_url: "",
        transfer_prefix: "VP",
        payment_instructions: "Chuyển khoản đúng số tiền và giữ nguyên nội dung VP... để hệ thống tự động đối soát.",
        is_active: 1,
        updated_at: now,
      },
      bank_sync_settings: {
        id: 1,
        auto_reconcile_enabled: 1,
        background_poll_enabled: 1,
        provider: "SEPAY_API",
        api_url: "https://userapi.sepay.vn/v2",
        api_token_masked: "••••••••••••SEPAY",
        poll_interval_seconds: 20,
        strict_account_match: 1,
        last_sync_status: "OK",
        last_sync_message: "Chế độ Demo Tĩnh (GitHub Pages) — Sẵn sàng đối soát tự động & CSV",
        last_synced_at: now,
      },
      priority_categories: [
        {
          id: 1,
          code: "STUDENT",
          name: "Học sinh / Sinh viên (HSSV)",
          description: "Dành cho Học sinh, Sinh viên có thẻ HSSV hoặc ảnh chụp Portal trường học.",
          is_active: 1,
          user_selectable: 1,
          created_at: now,
          updated_at: now,
        },
        {
          id: 2,
          code: "STAFF",
          name: "Cán bộ / Nhân viên (STAFF)",
          description: "Dành cho Cán bộ, Nhân viên nội bộ có thẻ nhân viên hoặc xác nhận đơn vị.",
          is_active: 1,
          user_selectable: 1,
          created_at: now,
          updated_at: now,
        },
      ],
      pass_plans: [
        {
          id: 1,
          code: "MONTHLY_STANDARD",
          name: "Vé Tháng Tiêu Chuẩn (30 Ngày)",
          description: "Đi lại không giới hạn số lượt quét QR trong 30 ngày liên tục. Tiết kiệm tối ưu cho người đi làm hằng ngày.",
          price: 100000,
          duration_days: 30,
          max_trips: null,
          badge_text: "KHÔNG GIỚI HẠN LƯỢT",
          is_active: 1,
          requires_priority: 0,
          audience_mode: "STANDARD_ONLY",
          target_priority_types: [],
          created_at: now,
          updated_at: now,
        },
        {
          id: 2,
          code: "MONTHLY_STUDENT",
          name: "Vé Tháng Ưu Đãi HSSV (30 Ngày)",
          description: "Gói vé tháng ưu đãi dành riêng cho Học sinh / Sinh viên (HSSV) đã xác minh — quét cổng 0 VNĐ không giới hạn lượt.",
          price: 60000,
          duration_days: 30,
          max_trips: null,
          badge_text: "ƯU ĐÃI HSSV",
          is_active: 1,
          requires_priority: 1,
          audience_mode: "PRIORITY_ONLY",
          target_priority_types: ["STUDENT"],
          created_at: now,
          updated_at: now,
        },
        {
          id: 3,
          code: "WEEKLY_COMMUTER",
          name: "Vé Tuần Linh Hoạt (7 Ngày)",
          description: "Trọn gói 7 ngày di chuyển không giới hạn số lần quét cổng.",
          price: 30000,
          duration_days: 7,
          max_trips: null,
          badge_text: "GÓI 7 NGÀY",
          is_active: 1,
          requires_priority: 0,
          audience_mode: "ALL",
          target_priority_types: [],
          created_at: now,
          updated_at: now,
        },
        {
          id: 4,
          code: "STAFF_UNLIMITED",
          name: "Vé Năm Tiêu Chuẩn STAFF (365 Ngày)",
          description: "Gói vé năm dành riêng cho Cán bộ / Nhân viên (STAFF) đã xác minh — hiệu lực 365 ngày không giới hạn lượt.",
          price: 1000,
          duration_days: 365,
          max_trips: null,
          badge_text: "KHÔNG GIỚI HẠN LƯỢT",
          is_active: 1,
          requires_priority: 1,
          audience_mode: "PRIORITY_ONLY",
          target_priority_types: ["STAFF"],
          created_at: now,
          updated_at: now,
        },
      ],
      users: [
        {
          id: 1,
          username: "admin",
          email: "admin@velopass.vn",
          password: "Admin@123456",
          full_name: "Điều hành Trung tâm VeloPass",
          phone: "0909000111",
          vehicle_plate: "",
          role: "SUPER_ADMIN",
          status: "ACTIVE",
          priority_type: "NONE",
          priority_status: "NONE",
          priority_card_code: "",
          priority_org: "",
          created_at: now,
        },
        {
          id: 2,
          username: "nguyenvana",
          email: "nguyenvana@example.com",
          password: "UserPass@123",
          full_name: "Nguyễn Văn A",
          phone: "0901234567",
          vehicle_plate: "59A-123.45",
          role: "USER",
          status: "ACTIVE",
          priority_type: "NONE",
          priority_status: "NONE",
          priority_card_code: "",
          priority_org: "",
          balance: 100000,
          total_topup: 104000,
          total_spent: 4000,
          wallet_status: "ACTIVE",
          card_number: "VP-2847-4013-2196",
          card_version: 1,
          issued_at: now,
          created_at: now,
        },
        {
          id: 3,
          username: "sinhvien",
          email: "sinhvien@edu.vn",
          password: "UserPass@123",
          full_name: "Trần Minh Thư",
          phone: "0912345678",
          vehicle_plate: "59S2-688.99",
          role: "USER",
          status: "ACTIVE",
          priority_type: "STUDENT",
          priority_status: "APPROVED",
          priority_card_code: "SV20261088",
          priority_org: "Đại học Quốc gia TP.HCM",
          balance: 64000,
          total_topup: 124000,
          total_spent: 60000,
          wallet_status: "ACTIVE",
          card_number: "VP-5190-8824-6612",
          card_version: 1,
          issued_at: now,
          created_at: now,
        },
        {
          id: 4,
          username: "nhanvien",
          email: "staff@velopass.vn",
          password: "UserPass@123",
          full_name: "Lê Hoàng Phúc",
          phone: "0987654321",
          vehicle_plate: "51F-889.01",
          role: "USER",
          status: "ACTIVE",
          priority_type: "STAFF",
          priority_status: "APPROVED",
          priority_card_code: "STF-0042",
          priority_org: "Khối Vận hành VeloPass",
          balance: 40000,
          total_topup: 40000,
          total_spent: 0,
          wallet_status: "ACTIVE",
          card_number: "VP-7731-1904-3308",
          card_version: 1,
          issued_at: now,
          created_at: now,
        },
      ],
      user_passes: [
        {
          id: 1,
          pass_code: "PASS-20261201-SV60K001",
          user_id: 3,
          plan_id: 2,
          plan_code: "MONTHLY_STUDENT",
          plan_name: "Vé Tháng Ưu Đãi HSSV (30 Ngày)",
          price_paid: 60000,
          starts_at: now,
          expires_at: passExp,
          max_trips: null,
          trips_used: 3,
          auto_renew: 0,
          status: "ACTIVE",
          created_at: now,
          updated_at: now,
        },
      ],
      qr_tokens: [],
      topups: [
        {
          id: 1,
          transaction_code: "TOP-20261201-INIT100K",
          user_id: 2,
          amount: 104000,
          topup_channel: "AUTO",
          approval_mode: "AUTO",
          purpose: "WALLET",
          target_plan_id: null,
          target_plan_name: null,
          payment_method_detail: "BANK_TRANSFER",
          transfer_content: "VP2A9901",
          bank_reference: "FT26335099812",
          note: "",
          status: "SUCCESS",
          created_at: now,
          updated_at: now,
        },
      ],
      usages: [
        {
          id: 1,
          transaction_code: "USE-20261201-DEMO0001",
          user_id: 2,
          card_number: "VP-2847-4013-2196",
          qr_token_id: 1,
          admin_id: 1,
          amount: 4000,
          payment_method: "WALLET",
          pass_id: null,
          balance_before: 104000,
          balance_after: 100000,
          status: "SUCCESS",
          created_at: now,
        },
      ],
      wallet_transactions: [
        {
          id: 2,
          transaction_code: "WLT-20261201-USAGE001",
          user_id: 2,
          transaction_type: "USAGE",
          approval_mode: "AUTO",
          amount: 4000,
          signed_amount: -4000,
          balance_before: 104000,
          balance_after: 100000,
          admin_name: "Điều hành Trung tâm VeloPass",
          description: "Quét Vé Lượt thẻ VP-2847-4013-2196 qua cổng kiểm soát (-4.000 VNĐ)",
          created_at: now,
        },
        {
          id: 1,
          transaction_code: "WLT-20261201-TOPUP001",
          user_id: 2,
          transaction_type: "TOPUP",
          approval_mode: "AUTO",
          amount: 104000,
          signed_amount: 104000,
          balance_before: 0,
          balance_after: 104000,
          admin_name: "Hệ thống tự động (SePay)",
          description: "Nạp tiền tự động thành công (TOP-20261201-INIT100K)",
          created_at: now,
        },
      ],
      scan_logs: [
        {
          id: 3,
          admin_id: 1,
          user_id: 2,
          user_name: "Nguyễn Văn A",
          username: "nguyenvana",
          vehicle_plate: "59A-123.45",
          priority_label: "Phổ thông",
          card_number: "VP-2847-4013-2196",
          transaction_code: "",
          pass_code: "",
          payment_method: "",
          status: "FAILED",
          error_code: "QR_ALREADY_USED",
          message: "Mã QR này đã được quét sử dụng trước đó (Báo trùng mã).",
          amount: 0,
          balance_before: 100000,
          balance_after: 100000,
          admin_name: "Điều hành Trung tâm VeloPass",
          created_at: now,
        },
        {
          id: 2,
          admin_id: 1,
          user_id: 3,
          user_name: "Trần Minh Thư",
          username: "sinhvien",
          vehicle_plate: "59S2-688.99",
          priority_label: "Học sinh / Sinh viên (HSSV)",
          card_number: "VP-5190-8824-6612",
          transaction_code: "USE-20261201-PASS0001",
          pass_code: "PASS-20261201-SV60K001",
          payment_method: "MONTHLY_PASS",
          status: "SUCCESS",
          error_code: "",
          message: "Quét hợp lệ bằng Vé Tháng PASS-20261201-SV60K001 (0 VNĐ)",
          amount: 0,
          balance_before: 64000,
          balance_after: 64000,
          admin_name: "Điều hành Trung tâm VeloPass",
          created_at: now,
        },
        {
          id: 1,
          admin_id: 1,
          user_id: 2,
          user_name: "Nguyễn Văn A",
          username: "nguyenvana",
          vehicle_plate: "59A-123.45",
          priority_label: "Phổ thông",
          card_number: "VP-2847-4013-2196",
          transaction_code: "USE-20261201-DEMO0001",
          pass_code: "",
          payment_method: "WALLET",
          status: "SUCCESS",
          error_code: "",
          message: "Quét hợp lệ thẻ VP-2847-4013-2196 (-4.000 VNĐ)",
          amount: 4000,
          balance_before: 104000,
          balance_after: 100000,
          admin_name: "Điều hành Trung tâm VeloPass",
          created_at: now,
        },
      ],
      priority_requests: [],
      support_requests: [],
      fare_history: [],
      reconcile_entries: [
        {
          id: 1,
          bank_tx_id: "FT26335099812",
          source: "SEPAY_API",
          amount_in: 104000,
          account_number: "0378791622",
          description: "MBVCB.78123.VP2A9901 chuyen tien",
          match_status: "MATCHED_AUTO_APPROVED",
          reconciled_note: "Đã tự động khớp đơn TOP-20261201-INIT100K",
          created_at: now,
        },
      ],
      notifications: [
        {
          id: 1,
          user_id: 2,
          type: "WELCOME",
          title: "Chào mừng đến với VeloPass 2.0!",
          message: "Thẻ điện tử VP-2847-4013-2196 đã sẵn sàng. Mã QR tự động đổi mới mỗi 5 giây để chống quét lặp.",
          is_read: 0,
          created_at: now,
        },
      ],
      audit_logs: [
        {
          id: 1,
          admin_id: 1,
          admin_name: "Điều hành Trung tâm VeloPass",
          admin_username: "admin",
          action: "INIT_STATIC_DEMO",
          target_type: "SYSTEM",
          target_id: "1",
          metadata_json: JSON.stringify({ mode: "GitHub Pages Serverless Engine", qr_ttl_seconds: 5 }),
          ip_address: "github.io",
          created_at: now,
        },
      ],
      reset_tokens: {},
    };
  }

  function loadDb() {
    try {
      const raw = localStorage.getItem(DB_KEY);
      if (raw) return JSON.parse(raw);
    } catch (_) {}
    const seeded = createSeedDb();
    saveDb(seeded);
    return seeded;
  }

  function saveDb(db) {
    try {
      localStorage.setItem(DB_KEY, JSON.stringify(db));
    } catch (_) {}
  }

  function getSession() {
    try {
      const raw = localStorage.getItem(SESSION_KEY);
      if (raw) return JSON.parse(raw);
    } catch (_) {}
    // Auto-select appropriate default session on direct deep link (/app/ or /admin/) so github.io works immediately!
    const path = window.location.pathname;
    const db = loadDb();
    if (path.includes("/admin")) {
      const adm = db.users.find((u) => u.role !== "USER") || db.users[0];
      const s = { user_id: adm.id, role: adm.role, username: adm.username, full_name: adm.full_name };
      localStorage.setItem(SESSION_KEY, JSON.stringify(s));
      return s;
    }
    if (path.includes("/app")) {
      const usr = db.users.find((u) => u.role === "USER") || db.users[1];
      const s = { user_id: usr.id, role: usr.role, username: usr.username, full_name: usr.full_name };
      localStorage.setItem(SESSION_KEY, JSON.stringify(s));
      return s;
    }
    return null;
  }

  function setSession(user) {
    if (!user) {
      localStorage.removeItem(SESSION_KEY);
      return;
    }
    localStorage.setItem(
      SESSION_KEY,
      JSON.stringify({
        user_id: user.id,
        role: user.role,
        username: user.username,
        full_name: user.full_name,
      })
    );
  }

  // --- Real-Time SSE Polyfill (Cross-tab BroadcastChannel + in-tab dispatch) ---
  const sseStreams = { user: new Set(), admin: new Set() };

  function emitEvent(channel, userId, eventName, data) {
    const packet = { channel, userId, eventName, data };
    dispatchLocalSSE(packet);
    if (bc) {
      try {
        bc.postMessage(packet);
      } catch (_) {}
    }
  }

  function dispatchLocalSSE(packet) {
    const sess = getSession();
    if (packet.channel === "admin") {
      sseStreams.admin.forEach((es) => es._emit(packet.eventName, packet.data));
    } else if (packet.channel === "user") {
      if (!packet.userId || (sess && sess.user_id === packet.userId)) {
        sseStreams.user.forEach((es) => es._emit(packet.eventName, packet.data));
      }
    }
  }

  if (bc) {
    bc.onmessage = (ev) => {
      if (ev && ev.data) dispatchLocalSSE(ev.data);
    };
  }

  class StaticEventSource {
    constructor(url) {
      this.url = String(url || "");
      this.listeners = {};
      this.readyState = 1;
      const isAdmin = this.url.includes("/api/admin/stream");
      this._bucket = isAdmin ? sseStreams.admin : sseStreams.user;
      this._bucket.add(this);
      setTimeout(() => {
        if (typeof this.onopen === "function") this.onopen({});
      }, 20);
    }
    addEventListener(type, fn) {
      if (!this.listeners[type]) this.listeners[type] = [];
      this.listeners[type].push(fn);
    }
    _emit(type, payload) {
      const fns = this.listeners[type] || [];
      const ev = { data: JSON.stringify(payload) };
      fns.forEach((fn) => {
        try {
          fn(ev);
        } catch (_) {}
      });
    }
    close() {
      this.readyState = 2;
      this._bucket.delete(this);
    }
  }
  window.EventSource = StaticEventSource;

  // --- Domain Helpers ---
  function priorityLabelsMap(db) {
    const m = { NONE: "Phổ thông" };
    db.priority_categories.forEach((c) => {
      m[c.code.toUpperCase()] = c.name;
    });
    return m;
  }

  function getActivePass(db, userId) {
    const now = Date.now();
    const list = db.user_passes.filter((p) => {
      if (p.user_id !== userId || p.status !== "ACTIVE") return false;
      const exp = new Date(p.expires_at).getTime();
      if (exp <= now) {
        p.status = "EXPIRED";
        return false;
      }
      if (p.max_trips !== null && p.trips_used >= p.max_trips) {
        p.status = "EXPIRED";
        return false;
      }
      return true;
    });
    if (!list.length) return null;
    const p = list[0];
    const remDays = Math.max(1, Math.ceil((new Date(p.expires_at).getTime() - now) / 86400000));
    return {
      ...p,
      remaining_days: remDays,
      price_paid_formatted: formatVND(p.price_paid),
      trips_label: p.max_trips ? `${p.trips_used}/${p.max_trips} lượt` : `${p.trips_used} lượt (Không giới hạn)`,
    };
  }

  function computeCardStatus(user, fare, hasPass) {
    if (user.status === "SUSPENDED" || user.wallet_status === "LOCKED") return "SUSPENDED";
    if (user.status !== "ACTIVE") return "PENDING";
    if (hasPass || Number(user.balance) >= Number(fare)) return "ACTIVE";
    return "INSUFFICIENT_BALANCE";
  }

  function filterPlansForUser(db, user) {
    const isApprovedPrio = user.priority_status === "APPROVED" && user.priority_type && user.priority_type !== "NONE";
    const uPrio = (user.priority_type || "NONE").toUpperCase();
    return db.pass_plans
      .filter((p) => {
        if (!p.is_active) return false;
        const mode = (p.audience_mode || (p.requires_priority ? "PRIORITY_ONLY" : "ALL")).toUpperCase();
        if (mode === "STANDARD_ONLY") return !isApprovedPrio;
        if (mode === "PRIORITY_ONLY") {
          if (!isApprovedPrio) return false;
          const targets = (p.target_priority_types || []).map((t) => String(t).toUpperCase());
          return targets.length === 0 || targets.includes(uPrio);
        }
        return true;
      })
      .map((p) => ({
        ...p,
        price_formatted: formatVND(p.price),
        daily_cost_formatted: formatVND(Math.round(p.price / Math.max(1, p.duration_days))),
      }));
  }

  function decorateTopup(db, t) {
    const u = db.users.find((x) => x.id === t.user_id) || {};
    const bank = db.bank_settings;
    const emv = buildVietQrPayload(bank.bank_bin, bank.account_number, t.amount, t.transfer_content);
    return {
      ...t,
      user_name: u.full_name || "Người dùng",
      username: u.username || "user",
      amount_formatted: formatVND(t.amount),
      bank_name: bank.bank_name,
      bank_short_name: bank.bank_short_name,
      account_number: bank.account_number,
      account_holder: bank.account_holder,
      channel_label: t.topup_channel === "MANUAL" ? "Nạp Thủ Công" : "Nạp Tự Động",
      payment_method_label:
        t.topup_channel === "MANUAL"
          ? t.payment_method_detail === "CASH_COUNTER"
            ? "Tiền mặt tại quầy"
            : "Chuyển khoản thủ công"
          : bank.bank_name,
      bank: { ...bank },
      qr: {
        emv_payload: emv,
        qr_svg_data_uri: makeQrSvgUri(emv),
        custom_bank_qr_url: bank.bank_qr_url || "",
      },
    };
  }

  function activatePassInDb(db, user, plan, pricePaid) {
    const now = nowIso();
    const currentActive = getActivePass(db, user.id);
    let expiresAt = addDaysIso(now, plan.duration_days);
    if (currentActive && currentActive.plan_id === plan.id && currentActive.max_trips === null) {
      const existingPass = db.user_passes.find((x) => x.id === currentActive.id);
      if (existingPass) {
        existingPass.expires_at = addDaysIso(existingPass.expires_at, plan.duration_days);
        existingPass.price_paid += pricePaid;
        existingPass.updated_at = now;
        return existingPass;
      }
    }
    const newPass = {
      id: ++db.seq.pass,
      pass_code: txCode("PASS"),
      user_id: user.id,
      plan_id: plan.id,
      plan_code: plan.code,
      plan_name: plan.name,
      price_paid: pricePaid,
      starts_at: now,
      expires_at: expiresAt,
      max_trips: plan.max_trips || null,
      trips_used: 0,
      auto_renew: 0,
      status: "ACTIVE",
      created_at: now,
      updated_at: now,
    };
    db.user_passes.unshift(newPass);
    return newPass;
  }

  function settleTopupOrder(db, topup, approvalMode, bankRef, adminUser) {
    const u = db.users.find((x) => x.id === topup.user_id);
    if (!u) throw apiErr("USER_NOT_FOUND", "Không tìm thấy người dùng.", 404);
    const now = nowIso();
    const balBefore = Number(u.balance);
    u.balance = balBefore + Number(topup.amount);
    u.total_topup = Number(u.total_topup || 0) + Number(topup.amount);

    topup.status = "SUCCESS";
    topup.approval_mode = approvalMode;
    topup.bank_reference = bankRef || txCode("BNK");
    topup.updated_at = now;

    db.wallet_transactions.unshift({
      id: ++db.seq.ledger,
      transaction_code: txCode("WLT"),
      user_id: u.id,
      transaction_type: "TOPUP",
      approval_mode: approvalMode,
      amount: topup.amount,
      signed_amount: topup.amount,
      balance_before: balBefore,
      balance_after: u.balance,
      admin_name: approvalMode === "AUTO" ? "Hệ thống tự động" : adminUser?.full_name || "Admin",
      description: `Nạp tiền [${approvalMode === "AUTO" ? "TỰ ĐỘNG" : "THỦ CÔNG"}] (${topup.transaction_code}) +${formatVND(topup.amount)}`,
      created_at: now,
    });

    let activatedPass = null;
    if (topup.purpose === "MONTHLY_PASS" && topup.target_plan_id) {
      const plan = db.pass_plans.find((p) => p.id === Number(topup.target_plan_id));
      if (plan && u.balance >= plan.price) {
        const b2 = u.balance;
        u.balance -= plan.price;
        u.total_spent = Number(u.total_spent || 0) + plan.price;
        activatedPass = activatePassInDb(db, u, plan, plan.price);
        db.wallet_transactions.unshift({
          id: ++db.seq.ledger,
          transaction_code: txCode("WLT"),
          user_id: u.id,
          transaction_type: "PASS_PURCHASE",
          approval_mode: approvalMode,
          amount: plan.price,
          signed_amount: -plan.price,
          balance_before: b2,
          balance_after: u.balance,
          admin_name: approvalMode === "AUTO" ? "Hệ thống tự động" : adminUser?.full_name || "Admin",
          description: `Tự động kích hoạt ${plan.name} từ đơn nạp ${topup.transaction_code}`,
          created_at: now,
        });
      }
    }

    db.notifications.unshift({
      id: ++db.seq.notif,
      user_id: u.id,
      type: "TOPUP_SUCCESS",
      title: "Nạp tiền thành công!",
      message: activatedPass
        ? `Đơn ${topup.transaction_code} đã duyệt và kích hoạt gói ${activatedPass.plan_name}!`
        : `Ví VeloPass vừa được cộng +${formatVND(topup.amount)}. Số dư mới: ${formatVND(u.balance)}.`,
      is_read: 0,
      created_at: now,
    });

    saveDb(db);
    emitEvent("user", u.id, "topup_confirmed", {
      topup_id: topup.id,
      amount: topup.amount,
      balance_after: u.balance,
      balance_formatted: formatVND(u.balance),
      activated_pass_code: activatedPass ? activatedPass.pass_code : null,
    });
    emitEvent("admin", null, "topup_confirmed", { topup_id: topup.id });
    return { topup, activatedPass, user: u };
  }

  function issueQrForUser(db, user, requestedMode) {
    const fare = Number(db.system_settings.fare_amount) || 4000;
    const ttl = Math.max(5, Number(db.system_settings.qr_ttl_seconds) || 5);
    const activePass = getActivePass(db, user.id);

    if (user.status === "SUSPENDED" || user.wallet_status === "LOCKED") {
      throw apiErr("SUSPENDED_ACCOUNT", "Tài khoản đang bị tạm khóa. Không thể kích hoạt mã QR.", 403);
    }

    let mode = (requestedMode || "").toUpperCase();
    if (mode === "MONTHLY") {
      if (!activePass) throw apiErr("NO_ACTIVE_PASS", "Bạn chưa có Vé Tháng đang hiệu lực.", 400);
    } else if (mode === "SINGLE") {
      if (Number(user.balance) < fare) {
        throw apiErr("INSUFFICIENT_BALANCE", `Số dư ví (${formatVND(user.balance)}) dưới mức ${formatVND(fare)}.`, 400);
      }
    } else {
      if (activePass) mode = "MONTHLY";
      else if (Number(user.balance) >= fare) mode = "SINGLE";
      else throw apiErr("INSUFFICIENT_BALANCE", "Số dư chưa đủ để mở mã QR.", 400);
    }

    // Revoke previous active tokens for same user + mode
    db.qr_tokens.forEach((qt) => {
      if (qt.user_id === user.id && qt.ticket_mode === mode && qt.status === "ACTIVE") {
        qt.status = "REVOKED";
      }
    });

    const tokenId = ++db.seq.qr;
    const jti = randHex(8);
    const expUnixSec = Math.floor(Date.now() / 1000) + ttl + 1; // +1s jitter tolerance
    const expIso = addSecondsIso(ttl);
    const labels = priorityLabelsMap(db);
    const prioCode = user.priority_status === "APPROVED" ? user.priority_type || "NONE" : "NONE";
    const corePayload = [
      "VPS1",
      jti,
      expUnixSec,
      mode === "MONTHLY" ? "M" : "S",
      user.id,
      Math.trunc(Number(user.balance)),
      user.card_number,
      asciiClean(user.vehicle_plate || "", 14),
      asciiClean(prioCode !== "NONE" ? labels[prioCode] || prioCode : "", 16),
      asciiClean(user.full_name, 22),
    ].join("|");
    const rawToken = `${corePayload}|${fnvSign(corePayload)}`;

    db.qr_tokens.unshift({
      id: tokenId,
      jti,
      raw_token: rawToken,
      user_id: user.id,
      ticket_mode: mode,
      status: "ACTIVE",
      used_at: null,
      expires_at: new Date(expUnixSec * 1000).toISOString(),
      created_at: nowIso(),
    });
    if (db.qr_tokens.length > 150) db.qr_tokens.length = 150;
    saveDb(db);

    return {
      token_id: tokenId,
      ticket_mode: mode,
      qr_token: rawToken,
      qr_svg_data_uri: makeQrSvgUri(rawToken),
      expires_at: expIso,
      ttl_seconds: ttl,
      card_number: user.card_number,
      card_status: "ACTIVE",
      has_active_pass: Boolean(activePass),
      active_pass: activePass,
      balance: user.balance,
      balance_formatted: formatVND(user.balance),
      fare_amount: mode === "MONTHLY" ? 0 : fare,
      fare_formatted: mode === "MONTHLY" ? "0 VNĐ (Vé Tháng)" : formatVND(fare),
      qr_active: true,
    };
  }

  function loadUsedCrossQrs() {
    try {
      return JSON.parse(localStorage.getItem(USED_CROSS_QR_KEY) || "{}");
    } catch (_) {
      return {};
    }
  }

  function saveUsedCrossQrs(mapObj) {
    try {
      localStorage.setItem(USED_CROSS_QR_KEY, JSON.stringify(mapObj));
    } catch (_) {}
  }

  function scanQrToken(db, adminUser, rawQrToken) {
    const token = String(rawQrToken || "").trim();
    const fare = Number(db.system_settings.fare_amount) || 4000;
    const ttl = Number(db.system_settings.qr_ttl_seconds) || 5;
    const now = nowIso();
    const nowSec = Math.floor(Date.now() / 1000);

    if (!token.startsWith("VPS1|")) {
      db.scan_logs.unshift({
        id: ++db.seq.scan,
        admin_id: adminUser.id,
        user_id: null,
        user_name: "Không xác định",
        card_number: "",
        status: "FAILED",
        error_code: "INVALID_QR",
        message: "Mã QR không hợp lệ hoặc không thuộc hệ thống VeloPass.",
        amount: 0,
        created_at: now,
      });
      saveDb(db);
      throw apiErr("INVALID_QR", "Mã QR không hợp lệ hoặc không thuộc hệ thống VeloPass.", 400);
    }

    const parts = token.split("|");
    if (parts.length !== 11) {
      throw apiErr("INVALID_QR", "Cấu trúc mã QR VeloPass không hợp lệ.", 400);
    }
    const sigProvided = parts[10];
    const core = parts.slice(0, 10).join("|");
    if (fnvSign(core) !== sigProvided) {
      throw apiErr("INVALID_QR", "Chữ ký bảo mật mã QR không hợp lệ (nghi ngờ giả mạo).", 400);
    }

    const [, jti, expSecStr, modeShort, uidStr, encodedBalStr, cardNum, plateClean, prioClean, nameClean] = parts;
    const expSec = Number(expSecStr);
    const mode = modeShort === "M" ? "MONTHLY" : "SINGLE";

    const usedMap = loadUsedCrossQrs();
    const localToken = db.qr_tokens.find((q) => q.jti === jti || q.raw_token === token);
    const localUser = db.users.find((u) => u.id === Number(uidStr) && u.role === "USER");

    // 1. Check ALREADY USED first (both cross-device usedMap & local qr_tokens)
    if (usedMap[jti] || (localToken && localToken.status === "USED")) {
      const prev = usedMap[jti] || {};
      const uName = localUser?.full_name || prev.user_name || nameClean || "Hành khách";
      const cNum = localUser?.card_number || prev.card_number || cardNum;
      const usedAt = localToken?.used_at || prev.used_at || now;
      const prevTx = prev.transaction_code || "";

      db.scan_logs.unshift({
        id: ++db.seq.scan,
        admin_id: adminUser.id,
        user_id: localUser?.id || null,
        user_name: uName,
        card_number: cNum,
        status: "FAILED",
        error_code: "QR_ALREADY_USED",
        message: "Mã QR này đã được quét sử dụng trước đó (Báo trùng mã).",
        amount: 0,
        created_at: now,
      });
      saveDb(db);
      emitEvent("admin", null, "scan_completed", { status: "FAILED", error_code: "QR_ALREADY_USED" });

      throw apiErr("QR_ALREADY_USED", "Mã QR này đã được sử dụng trước đó. Không thể quét lại!", 409, {
        already_used: true,
        user_name: uName,
        card_number: cNum,
        used_at: usedAt,
        previous_transaction_code: prevTx,
      });
    }

    // 2. Check REVOKED or EXPIRED (5-second auto-reset window)
    if ((localToken && localToken.status === "REVOKED") || nowSec > expSec) {
      if (localToken && localToken.status === "ACTIVE") localToken.status = "EXPIRED";
      db.scan_logs.unshift({
        id: ++db.seq.scan,
        admin_id: adminUser.id,
        user_id: localUser?.id || null,
        user_name: localUser?.full_name || nameClean,
        card_number: localUser?.card_number || cardNum,
        status: "FAILED",
        error_code: "EXPIRED_QR",
        message: `Mã QR đã hết hạn (${ttl} giây). Vui lòng quét mã mới nhất!`,
        amount: 0,
        created_at: now,
      });
      saveDb(db);
      throw apiErr(
        "EXPIRED_QR",
        `Mã QR đã hết hạn (${ttl} giây). Vui lòng quét mã QR mới trên màn hình hành khách!`,
        400
      );
    }

    // 3. Execute atomic deduction (supports both local same-browser user & cross-device phone QR!)
    const txIdCode = txCode("USE");
    let userName = nameClean || "Hành khách VeloPass";
    let username = "passenger";
    let vehiclePlate = plateClean || "";
    let prioLabel = prioClean || null;
    let balBefore = Number(encodedBalStr) || 0;
    let balAfter = balBefore;
    let paymentMethod = mode === "MONTHLY" ? "MONTHLY_PASS" : "WALLET";
    let effectiveAmount = mode === "MONTHLY" ? 0 : fare;
    let passCode = mode === "MONTHLY" ? "PASS-ACTIVE" : null;
    let passName = mode === "MONTHLY" ? "Vé Tháng VeloPass" : null;

    if (localUser) {
      if (localUser.status === "SUSPENDED" || localUser.wallet_status === "LOCKED") {
        throw apiErr("SUSPENDED_ACCOUNT", "Tài khoản người dùng đang bị khóa.", 403);
      }
      userName = localUser.full_name;
      username = localUser.username;
      vehiclePlate = localUser.vehicle_plate || "";
      const labels = priorityLabelsMap(db);
      prioLabel =
        localUser.priority_status === "APPROVED" && localUser.priority_type !== "NONE"
          ? labels[localUser.priority_type] || localUser.priority_type
          : null;

      balBefore = Number(localUser.balance);
      const activePass = getActivePass(db, localUser.id);
      if (mode === "MONTHLY") {
        if (!activePass) throw apiErr("EXPIRED_QR", "Vé Tháng của hành khách đã hết hạn hiệu lực.", 400);
        paymentMethod = "MONTHLY_PASS";
        effectiveAmount = 0;
        balAfter = balBefore;
        passCode = activePass.pass_code;
        passName = activePass.plan_name;
        const rawPass = db.user_passes.find((p) => p.id === activePass.id);
        if (rawPass) rawPass.trips_used += 1;
      } else {
        if (balBefore < fare) {
          throw apiErr("INSUFFICIENT_BALANCE", `Số dư ví không đủ (${formatVND(balBefore)} / cần ${formatVND(fare)}).`, 400);
        }
        paymentMethod = "WALLET";
        effectiveAmount = fare;
        balAfter = balBefore - fare;
        localUser.balance = balAfter;
        localUser.total_spent = Number(localUser.total_spent || 0) + fare;

        db.wallet_transactions.unshift({
          id: ++db.seq.ledger,
          transaction_code: txCode("WLT"),
          user_id: localUser.id,
          transaction_type: "USAGE",
          approval_mode: "AUTO",
          amount: fare,
          signed_amount: -fare,
          balance_before: balBefore,
          balance_after: balAfter,
          admin_name: adminUser.full_name,
          description: `Quét Vé Lượt thẻ ${localUser.card_number} qua cổng kiểm soát (-${formatVND(fare)})`,
          created_at: now,
        });
      }

      if (localToken) {
        localToken.status = "USED";
        localToken.used_at = now;
      }
      // Revoke any remaining active token for this mode so phone stays on consumed receipt!
      db.qr_tokens.forEach((q) => {
        if (q.user_id === localUser.id && q.ticket_mode === mode && q.status === "ACTIVE") {
          q.status = "REVOKED";
        }
      });

      db.usages.unshift({
        id: ++db.seq.usage,
        transaction_code: txIdCode,
        user_id: localUser.id,
        card_number: localUser.card_number,
        qr_token_id: localToken ? localToken.id : 0,
        admin_id: adminUser.id,
        amount: effectiveAmount,
        payment_method: paymentMethod,
        balance_before: balBefore,
        balance_after: balAfter,
        status: "SUCCESS",
        created_at: now,
      });
    } else {
      // Cross-device scan (e.g. Phone QR scanned by Laptop webcam!)
      if (mode !== "MONTHLY") {
        if (balBefore < fare) {
          throw apiErr("INSUFFICIENT_BALANCE", "Số dư thẻ không đủ 4.000 VNĐ để qua cổng.", 400);
        }
        balAfter = balBefore - fare;
      }
    }

    usedMap[jti] = {
      used_at: now,
      user_name: userName,
      card_number: localUser?.card_number || cardNum,
      transaction_code: txIdCode,
    };
    saveUsedCrossQrs(usedMap);

    const amtFmt = paymentMethod === "MONTHLY_PASS" ? "0 VNĐ (Vé Tháng)" : `-${formatVND(effectiveAmount)}`;
    db.scan_logs.unshift({
      id: ++db.seq.scan,
      admin_id: adminUser.id,
      user_id: localUser?.id || null,
      user_name: userName,
      username,
      vehicle_plate: vehiclePlate,
      priority_label: prioLabel || "Phổ thông",
      card_number: localUser?.card_number || cardNum,
      transaction_code: txIdCode,
      pass_code: passCode || "",
      payment_method: paymentMethod,
      status: "SUCCESS",
      error_code: "",
      message:
        paymentMethod === "MONTHLY_PASS"
          ? `Quét hợp lệ bằng Vé Tháng ${passCode} (0 VNĐ)`
          : `Quét hợp lệ thẻ ${localUser?.card_number || cardNum} (-${formatVND(effectiveAmount)})`,
      amount: effectiveAmount,
      balance_before: balBefore,
      balance_after: balAfter,
      admin_name: adminUser.full_name,
      created_at: now,
    });
    saveDb(db);

    const resultPayload = {
      status: "SUCCESS",
      idempotent_replay: false,
      payment_method: paymentMethod,
      pass_name: passName,
      pass_code: passCode,
      transaction_code: txIdCode,
      user_id: localUser?.id || Number(uidStr),
      user_name: userName,
      username,
      vehicle_plate: vehiclePlate,
      priority_label: prioLabel,
      card_number: localUser?.card_number || cardNum,
      card_status_after: "ACTIVE",
      amount: effectiveAmount,
      amount_formatted: amtFmt,
      balance_before: balBefore,
      balance_before_formatted: formatVND(balBefore),
      balance_after: balAfter,
      balance_after_formatted: formatVND(balAfter),
      scanned_at: now,
      admin_name: adminUser.full_name,
      qr_reissued: true,
      qr_consumed: true,
      used_token_id: localToken ? localToken.id : 0,
    };

    if (localUser) {
      emitEvent("user", localUser.id, "card_scanned", {
        transaction_code: txIdCode,
        ticket_mode: mode,
        used_token_id: localToken ? localToken.id : 0,
        qr_consumed: true,
        payment_method: paymentMethod,
        amount: effectiveAmount,
        amount_formatted: amtFmt,
        balance_before: balBefore,
        balance_after: balAfter,
        balance_formatted: formatVND(balAfter),
        card_status: "ACTIVE",
        next_qr: null,
        scanned_at: now,
      });
    }
    emitEvent("admin", null, "scan_completed", resultPayload);
    return resultPayload;
  }

  function apiErr(code, message, status = 400, details = {}) {
    const e = new Error(message);
    e.isApiErr = true;
    e.code = code;
    e.message = message;
    e.status = status;
    e.details = details;
    return e;
  }

  function jsonResponse(status, obj, extraHeaders = {}) {
    return new Response(JSON.stringify(obj), {
      status,
      headers: Object.assign({ "Content-Type": "application/json; charset=utf-8" }, extraHeaders),
    });
  }

  function csvResponse(filename, rows) {
    const esc = (v) => {
      const s = v === null || v === undefined ? "" : String(v);
      return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const csvText = "\uFEFF" + rows.map((r) => r.map(esc).join(",")).join("\r\n");
    return new Response(csvText, {
      status: 200,
      headers: {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": `attachment; filename="${filename}"`,
      },
    });
  }

  function parseCsvText(text) {
    const clean = String(text || "").replace(/^\uFEFF/, "").trim();
    if (!clean) return [];
    const lines = clean.split(/\r?\n/).filter((l) => l.trim());
    if (lines.length < 2) return [];
    const splitRow = (line) => {
      const out = [];
      let cur = "";
      let inQ = false;
      for (let i = 0; i < line.length; i++) {
        const ch = line[i];
        if (ch === '"') {
          if (inQ && line[i + 1] === '"') {
            cur += '"';
            i++;
          } else inQ = !inQ;
        } else if (ch === "," && !inQ) {
          out.push(cur.trim());
          cur = "";
        } else cur += ch;
      }
      out.push(cur.trim());
      return out;
    };
    const headers = splitRow(lines[0]).map((h) => h.toLowerCase().trim());
    return lines.slice(1).map((line) => {
      const vals = splitRow(line);
      const obj = {};
      headers.forEach((h, idx) => {
        obj[h] = vals[idx] ?? "";
      });
      return obj;
    });
  }

  // --- Complete API Router ---
  async function handleApiRequest(urlObj, method, rawBody) {
    const path = urlObj.pathname.replace(/^.*\/api\//, "/api/");
    const q = urlObj.searchParams;
    const db = loadDb();
    const sess = getSession();

    let body = {};
    if (rawBody instanceof FormData) {
      const file = rawBody.get("file");
      if (file && typeof file.text === "function") {
        body._csvText = await file.text();
      }
    } else if (typeof rawBody === "string" && rawBody.trim()) {
      try {
        body = JSON.parse(rawBody);
      } catch (_) {}
    } else if (rawBody && typeof rawBody === "object") {
      body = rawBody;
    }

    const requireUser = () => {
      if (!sess) throw apiErr("UNAUTHORIZED", "Vui lòng đăng nhập.", 401);
      const u = db.users.find((x) => x.id === sess.user_id);
      if (!u) throw apiErr("UNAUTHORIZED", "Phiên đăng nhập không hợp lệ.", 401);
      return u;
    };

    const requireAdmin = () => {
      const u = requireUser();
      if (u.role === "USER") throw apiErr("FORBIDDEN", "Khu vực chỉ dành cho Quản trị viên.", 403);
      return u;
    };

    // ---------------- AUTH ----------------
    if (path === "/api/auth/login" && method === "POST") {
      const idf = String(body.identifier || "").trim().toLowerCase();
      const pw = String(body.password || "");
      const u = db.users.find(
        (x) => x.username.toLowerCase() === idf || (x.email && x.email.toLowerCase() === idf)
      );
      if (!u || u.password !== pw) {
        throw apiErr("INVALID_CREDENTIALS", "Tên đăng nhập hoặc mật khẩu không chính xác.", 401);
      }
      setSession(u);
      const target = u.role === "USER" ? window.__VP_ROUTE_URL__("/app") : window.__VP_ROUTE_URL__("/admin");
      return { user: u, redirect_to: target };
    }

    if (path === "/api/auth/register" && method === "POST") {
      const username = String(body.username || "").trim();
      const email = String(body.email || "").trim();
      if (db.users.some((x) => x.username.toLowerCase() === username.toLowerCase())) {
        throw apiErr("USERNAME_TAKEN", "Tên đăng nhập này đã tồn tại.", 409);
      }
      if (db.users.some((x) => x.email.toLowerCase() === email.toLowerCase())) {
        throw apiErr("EMAIL_TAKEN", "Email này đã được sử dụng.", 409);
      }
      const now = nowIso();
      const cNum = `VP-${Math.floor(1000 + Math.random() * 9000)}-${Math.floor(1000 + Math.random() * 9000)}-${Math.floor(1000 + Math.random() * 9000)}`;
      const newUser = {
        id: ++db.seq.user,
        username,
        email,
        password: String(body.password || "UserPass@123"),
        full_name: String(body.full_name || username).trim(),
        phone: String(body.phone || "").trim(),
        vehicle_plate: "",
        role: "USER",
        status: "ACTIVE",
        priority_type: "NONE",
        priority_status: "NONE",
        priority_card_code: "",
        priority_org: "",
        balance: 0,
        total_topup: 0,
        total_spent: 0,
        wallet_status: "ACTIVE",
        card_number: cNum,
        card_version: 1,
        issued_at: now,
        created_at: now,
      };
      db.users.unshift(newUser);
      db.notifications.unshift({
        id: ++db.seq.notif,
        user_id: newUser.id,
        type: "WELCOME",
        title: "Phát hành thẻ VeloPass thành công!",
        message: `Mã thẻ điện tử của bạn là ${cNum}. Hãy nạp tiền hoặc mua Vé Tháng để bắt đầu sử dụng.`,
        is_read: 0,
        created_at: now,
      });
      saveDb(db);
      return { user_id: newUser.id, card_number: cNum };
    }

    if (path === "/api/auth/logout" && method === "POST") {
      setSession(null);
      return { logged_out: true };
    }

    if (path === "/api/auth/forgot-password" && method === "POST") {
      const email = String(body.email || "").trim().toLowerCase();
      const u = db.users.find((x) => x.email && x.email.toLowerCase() === email);
      if (!u) throw apiErr("EMAIL_NOT_FOUND", "Không tìm thấy tài khoản với email này.", 404);
      const tok = `RST-${randHex(8)}`;
      db.reset_tokens[tok] = u.id;
      saveDb(db);
      return { reset_token_preview: tok };
    }

    if (path === "/api/auth/reset-password" && method === "POST") {
      const uid = db.reset_tokens[String(body.token || "").trim()];
      if (!uid) throw apiErr("INVALID_RESET_TOKEN", "Mã khôi phục không hợp lệ hoặc đã hết hạn.", 400);
      const u = db.users.find((x) => x.id === uid);
      if (u) u.password = String(body.new_password || "");
      delete db.reset_tokens[String(body.token || "").trim()];
      saveDb(db);
      return { updated: true };
    }

    if (path === "/api/auth/change-password" && method === "POST") {
      const u = requireUser();
      if (body.current_password && u.password !== body.current_password) {
        throw apiErr("WRONG_PASSWORD", "Mật khẩu hiện tại không đúng.", 400);
      }
      u.password = String(body.new_password || u.password);
      saveDb(db);
      return { changed: true };
    }

    // ---------------- USER DASHBOARD & PROFILE ----------------
    if (path === "/api/user/dashboard" && method === "GET") {
      const u = requireUser();
      if (u.role !== "USER") {
        // If Admin navigated to /app/, switch to default demo user smoothly
        const fallback = db.users.find((x) => x.role === "USER") || u;
        setSession(fallback);
        return handleApiRequest(urlObj, method, rawBody);
      }
      const sys = db.system_settings;
      const fare = Number(sys.fare_amount);
      const activePass = getActivePass(db, u.id);
      const labels = priorityLabelsMap(db);
      const cStatus = computeCardStatus(u, fare, Boolean(activePass));
      const pCode = (u.priority_type || "NONE").toUpperCase();
      const notifs = db.notifications.filter((n) => n.user_id === u.id);
      const usages = db.usages
        .filter((x) => x.user_id === u.id)
        .map((x) => ({
          ...x,
          amount_formatted: x.payment_method === "MONTHLY_PASS" ? "0 VNĐ (Vé Tháng)" : `-${formatVND(x.amount)}`,
          balance_before_formatted: formatVND(x.balance_before),
          balance_after_formatted: formatVND(x.balance_after),
        }));
      const topups = db.topups.filter((x) => x.user_id === u.id).map((t) => decorateTopup(db, t));
      saveDb(db);

      return {
        user: {
          ...u,
          priority_label: labels[pCode] || pCode,
        },
        wallet: {
          balance: u.balance,
          balance_formatted: formatVND(u.balance),
          total_topup: u.total_topup || 0,
          total_topup_formatted: formatVND(u.total_topup || 0),
          total_spent: u.total_spent || 0,
          total_spent_formatted: formatVND(u.total_spent || 0),
          remaining_trips: Math.floor(Number(u.balance) / fare),
          low_balance: Number(u.balance) < Number(sys.low_balance_threshold) && !activePass,
          status: u.wallet_status || "ACTIVE",
        },
        card: {
          card_number: u.card_number,
          status: cStatus,
          qr_enabled: cStatus === "ACTIVE",
          issued_at: u.issued_at,
        },
        system: {
          fare_amount: fare,
          fare_formatted: formatVND(fare),
          qr_ttl_seconds: sys.qr_ttl_seconds,
          low_balance_threshold: sys.low_balance_threshold,
          low_balance_formatted: formatVND(sys.low_balance_threshold),
        },
        active_pass: activePass,
        pass_plans: filterPlansForUser(db, u),
        priority_categories: db.priority_categories.filter((c) => c.is_active && c.user_selectable),
        recent_usage: usages.slice(0, 6),
        recent_topups: topups.slice(0, 6),
        notifications: notifs.slice(0, 30),
        unread_notifications: notifs.filter((n) => !n.is_read).length,
      };
    }

    if (path === "/api/user/profile" && (method === "PUT" || method === "POST")) {
      const u = requireUser();
      if (body.full_name) u.full_name = String(body.full_name).trim();
      if (body.phone !== undefined) u.phone = String(body.phone || "").trim();
      if (body.vehicle_plate !== undefined) u.vehicle_plate = String(body.vehicle_plate || "").trim().toUpperCase();
      saveDb(db);
      return { user: u };
    }

    if (path === "/api/user/notifications/read-all" && method === "POST") {
      const u = requireUser();
      db.notifications.forEach((n) => {
        if (n.user_id === u.id) n.is_read = 1;
      });
      saveDb(db);
      return { ok: true };
    }

    if (path === "/api/user/transactions" && method === "GET") {
      const u = requireUser();
      return {
        usages: db.usages
          .filter((x) => x.user_id === u.id)
          .map((x) => ({
            ...x,
            amount_formatted: x.payment_method === "MONTHLY_PASS" ? "0 VNĐ (Vé Tháng)" : `-${formatVND(x.amount)}`,
            balance_before_formatted: formatVND(x.balance_before),
            balance_after_formatted: formatVND(x.balance_after),
          })),
        topups: db.topups.filter((x) => x.user_id === u.id).map((t) => decorateTopup(db, t)),
        ledger: db.wallet_transactions
          .filter((x) => x.user_id === u.id)
          .map((l) => ({
            ...l,
            balance_before_formatted: formatVND(l.balance_before),
            balance_after_formatted: formatVND(l.balance_after),
            signed_amount_formatted: (l.signed_amount >= 0 ? "+" : "-") + formatVND(Math.abs(l.signed_amount)),
          })),
      };
    }

    if (path === "/api/user/priority" && method === "GET") {
      const u = requireUser();
      const labels = priorityLabelsMap(db);
      return {
        categories: db.priority_categories.filter((c) => c.is_active && c.user_selectable),
        requests: db.priority_requests
          .filter((r) => r.user_id === u.id)
          .map((r) => ({ ...r, priority_label: labels[r.priority_type] || r.priority_type })),
      };
    }

    if (path === "/api/user/priority" && method === "POST") {
      const u = requireUser();
      const pType = String(body.priority_type || "STUDENT").toUpperCase();
      const labels = priorityLabelsMap(db);
      const reqItem = {
        id: ++db.seq.preq,
        user_id: u.id,
        priority_type: pType,
        priority_label: labels[pType] || pType,
        id_card_code: String(body.id_card_code || "").trim(),
        organization_name: String(body.organization_name || "").trim(),
        proof_note: String(body.proof_note || "").trim(),
        proof_image_data: String(body.proof_image_data || ""),
        status: "PENDING",
        admin_note: "",
        created_at: nowIso(),
      };
      db.priority_requests.unshift(reqItem);
      u.priority_type = pType;
      u.priority_status = "PENDING";
      u.priority_card_code = reqItem.id_card_code;
      u.priority_org = reqItem.organization_name;
      saveDb(db);
      emitEvent("admin", null, "priority_submitted", { request_id: reqItem.id });
      return reqItem;
    }

    if (path === "/api/user/support" && method === "GET") {
      const u = requireUser();
      return { support_requests: db.support_requests.filter((s) => s.user_id === u.id) };
    }

    if (path === "/api/user/support" && method === "POST") {
      const u = requireUser();
      const item = {
        id: ++db.seq.support,
        user_id: u.id,
        user_name: u.full_name,
        card_number: u.card_number,
        subject: String(body.subject || "").trim(),
        message: String(body.message || "").trim(),
        status: "OPEN",
        admin_note: "",
        created_at: nowIso(),
      };
      db.support_requests.unshift(item);
      saveDb(db);
      return item;
    }

    // ---------------- DYNAMIC QR (5S AUTO-RESET & SCAN) ----------------
    if (path === "/api/qr/issue" && method === "POST") {
      const u = requireUser();
      return issueQrForUser(db, u, body.ticket_mode);
    }

    if (path === "/api/qr/current" && method === "GET") {
      const u = requireUser();
      const fare = Number(db.system_settings.fare_amount) || 4000;
      const activePass = getActivePass(db, u.id);
      const lastU = db.usages.find((x) => x.user_id === u.id && x.status === "SUCCESS");
      return {
        card_number: u.card_number,
        card_status: computeCardStatus(u, fare, Boolean(activePass)),
        qr_eligible: computeCardStatus(u, fare, Boolean(activePass)) === "ACTIVE",
        has_active_pass: Boolean(activePass),
        active_pass: activePass,
        last_usage: lastU
          ? {
              id: lastU.id,
              transaction_code: lastU.transaction_code,
              qr_token_id: lastU.qr_token_id,
              amount_formatted:
                lastU.payment_method === "MONTHLY_PASS" ? "0 VNĐ (Vé Tháng)" : `-${formatVND(lastU.amount)}`,
              balance_formatted: formatVND(lastU.balance_after),
              scanned_at: lastU.created_at,
            }
          : null,
      };
    }

    if (path === "/api/qr/scan" && method === "POST") {
      const adm = requireAdmin();
      return scanQrToken(db, adm, body.qr_token);
    }

    // ---------------- TOP-UPS & PASSES ----------------
    if (path === "/api/topups" && method === "POST") {
      const u = requireUser();
      let amt = Number(body.amount || 0);
      let planName = null;
      if (body.purpose === "MONTHLY_PASS" && body.target_plan_id) {
        const pl = db.pass_plans.find((p) => p.id === Number(body.target_plan_id));
        if (!pl) throw apiErr("PLAN_NOT_FOUND", "Không tìm thấy gói Vé Tháng.", 404);
        amt = Number(pl.price);
        planName = pl.name;
      }
      if (amt < 1000) throw apiErr("INVALID_AMOUNT", "Số tiền nạp tối thiểu là 4.000 VNĐ.", 400);
      const prefix = db.bank_settings.transfer_prefix || "VP";
      const order = {
        id: ++db.seq.topup,
        transaction_code: txCode("TOP"),
        user_id: u.id,
        amount: amt,
        topup_channel: body.topup_channel === "MANUAL" ? "MANUAL" : "AUTO",
        approval_mode: null,
        purpose: body.purpose === "MONTHLY_PASS" ? "MONTHLY_PASS" : "WALLET",
        target_plan_id: body.target_plan_id ? Number(body.target_plan_id) : null,
        target_plan_name: planName,
        payment_method_detail: body.payment_method_detail || "BANK_TRANSFER",
        transfer_content: `${prefix}${u.id}${randHex(5)}`,
        bank_reference: "",
        note: String(body.note || ""),
        status: body.topup_channel === "MANUAL" ? "PROCESSING" : "PENDING",
        created_at: nowIso(),
        updated_at: nowIso(),
      };
      db.topups.unshift(order);
      saveDb(db);
      emitEvent("admin", null, "topup_created", { topup_id: order.id });
      return decorateTopup(db, order);
    }

    const topupIdMatch = path.match(/^\/api\/topups\/(\d+)(?:\/([a-z-]+))?$/);
    if (topupIdMatch) {
      const u = requireUser();
      const tid = Number(topupIdMatch[1]);
      const action = topupIdMatch[2] || "";
      const order = db.topups.find((t) => t.id === tid && t.user_id === u.id);
      if (!order) throw apiErr("NOT_FOUND", "Không tìm thấy đơn nạp tiền.", 404);

      if (!action && method === "GET") return decorateTopup(db, order);
      if (action === "report-transferred" && method === "POST") {
        order.status = "PROCESSING";
        order.updated_at = nowIso();
        saveDb(db);
        emitEvent("admin", null, "topup_processing", { topup_id: order.id });
        return decorateTopup(db, order);
      }
      if (action === "cancel" && method === "POST") {
        order.status = "CANCELLED";
        order.updated_at = nowIso();
        saveDb(db);
        return decorateTopup(db, order);
      }
      if (action === "auto-check" && method === "POST") {
        // On static GitHub Pages demo, clicking "Kiểm tra giao dịch tự động" simulates SePay webhook match!
        if (["PENDING", "PROCESSING"].includes(order.status)) {
          settleTopupOrder(db, order, "AUTO", `SEPAY-${randHex(8)}`, null);
        }
        return decorateTopup(db, order);
      }
    }

    if (path === "/api/passes/my" && method === "GET") {
      const u = requireUser();
      const activePass = getActivePass(db, u.id);
      const passes = db.user_passes
        .filter((p) => p.user_id === u.id)
        .map((p) => ({
          ...p,
          price_paid_formatted: formatVND(p.price_paid),
          trips_label: p.max_trips ? `${p.trips_used}/${p.max_trips} lượt` : `${p.trips_used} lượt (Không giới hạn)`,
        }));
      return {
        active_pass: activePass,
        plans: filterPlansForUser(db, u),
        passes,
      };
    }

    if (path === "/api/passes/purchase" && method === "POST") {
      const u = requireUser();
      const allowed = filterPlansForUser(db, u);
      const plan = allowed.find((p) => p.id === Number(body.plan_id));
      if (!plan) throw apiErr("PLAN_NOT_ELIGIBLE", "Gói Vé Tháng này không khả dụng cho đối tượng của bạn.", 403);
      if (Number(u.balance) < Number(plan.price)) {
        throw apiErr(
          "INSUFFICIENT_BALANCE",
          `Số dư ví (${formatVND(u.balance)}) chưa đủ ${formatVND(plan.price)} để đăng ký gói này.`,
          400
        );
      }
      const bBefore = Number(u.balance);
      u.balance = bBefore - Number(plan.price);
      u.total_spent = Number(u.total_spent || 0) + Number(plan.price);
      const passObj = activatePassInDb(db, u, plan, Number(plan.price));
      db.wallet_transactions.unshift({
        id: ++db.seq.ledger,
        transaction_code: txCode("WLT"),
        user_id: u.id,
        transaction_type: "PASS_PURCHASE",
        approval_mode: "AUTO",
        amount: plan.price,
        signed_amount: -plan.price,
        balance_before: bBefore,
        balance_after: u.balance,
        admin_name: "Hệ thống tự động",
        description: `Đăng ký ${plan.name} (${passObj.pass_code})`,
        created_at: nowIso(),
      });
      saveDb(db);
      const nextQr = issueQrForUser(db, u, "MONTHLY");
      return { pass: passObj, next_qr: nextQr };
    }

    const passRenewMatch = path.match(/^\/api\/passes\/(\d+)\/auto-renew$/);
    if (passRenewMatch && method === "POST") {
      const u = requireUser();
      const p = db.user_passes.find((x) => x.id === Number(passRenewMatch[1]) && x.user_id === u.id);
      if (p) p.auto_renew = body.auto_renew ? 1 : 0;
      saveDb(db);
      return { ok: true };
    }

    // ---------------- ADMIN OPERATIONS ----------------
    if (path === "/api/admin/dashboard" && method === "GET") {
      requireAdmin();
      const passengerUsers = db.users.filter((u) => u.role === "USER");
      const fare = Number(db.system_settings.fare_amount);
      let activeCards = 0;
      let suspendedCards = 0;
      let totalTopup = 0;
      let totalSpent = 0;
      passengerUsers.forEach((u) => {
        const st = computeCardStatus(u, fare, Boolean(getActivePass(db, u.id)));
        if (st === "ACTIVE") activeCards++;
        if (st === "SUSPENDED") suspendedCards++;
        totalTopup += Number(u.total_topup || 0);
        totalSpent += Number(u.total_spent || 0);
      });

      const today = new Date().toISOString().slice(0, 10);
      return {
        kpis: {
          total_users: passengerUsers.length,
          active_cards: activeCards,
          suspended_cards: suspendedCards,
          total_topup: totalTopup,
          total_topup_formatted: formatVND(totalTopup),
          total_spent: totalSpent,
          total_spent_formatted: formatVND(totalSpent),
          success_scans: db.scan_logs.filter((s) => s.status === "SUCCESS").length,
          failed_scans: db.scan_logs.filter((s) => s.status !== "SUCCESS").length,
          pending_topups: db.topups.filter((t) => ["PENDING", "PROCESSING"].includes(t.status)).length,
          open_support: db.support_requests.filter((s) => s.status !== "RESOLVED").length,
          active_passes: passengerUsers.filter((u) => Boolean(getActivePass(db, u.id))).length,
          auto_approved_topups: db.topups.filter((t) => t.status === "SUCCESS" && t.approval_mode === "AUTO").length,
        },
        period: q.get("period") || "day",
        chart: [{ label: today, topup_amount: totalTopup, usage_amount: totalSpent, scan_count: db.usages.length }],
        recent_scans: db.scan_logs.slice(0, 15).map((s) => ({
          ...s,
          amount_formatted: s.amount ? `-${formatVND(s.amount)}` : "0 VNĐ",
        })),
      };
    }

    function filterAndEnrichScanLogs() {
      const st = (q.get("status") || "").toUpperCase();
      const sType = (q.get("scan_type") || "").toUpperCase();
      const uq = (q.get("user") || "").toLowerCase();
      const dFrom = q.get("date_from") || "";
      const dTo = q.get("date_to") || "";
      const labels = priorityLabelsMap(db);

      let walletCnt = 0;
      let passCnt = 0;
      let failedCnt = 0;

      const enriched = db.scan_logs
        .map((s) => {
          const u = db.users.find((x) => x.id === s.user_id) || {};
          const pCode = (u.priority_type || "NONE").toUpperCase();
          const prioLabel =
            s.priority_label ||
            (u.priority_status === "APPROVED" && pCode !== "NONE" ? labels[pCode] || pCode : "Phổ thông");
          const isPass =
            s.status === "SUCCESS" &&
            (s.payment_method === "MONTHLY_PASS" ||
              (Number(s.amount || 0) === 0 && String(s.message || "").includes("Vé Tháng")));
          let cat = "WALLET";
          let catLabel = "Vé Lượt (Trừ ví)";
          let signedAmt = -Number(s.amount || 0);
          let amtFmt = s.amount ? `-${formatVND(s.amount)}` : "0 VNĐ";
          if (s.status !== "SUCCESS") {
            cat = "FAILED";
            catLabel = `Quét lỗi (${s.error_code || "FAILED"})`;
            signedAmt = 0;
            amtFmt = "0 VNĐ";
          } else if (isPass) {
            cat = "MONTHLY_PASS";
            catLabel = "Vé Tháng (0 VNĐ)";
            signedAmt = 0;
            amtFmt = "0 VNĐ (Vé Tháng)";
          }
          return {
            ...s,
            user_name: s.user_name || u.full_name || "Không xác định",
            username: s.username || u.username || "",
            vehicle_plate: s.vehicle_plate ?? u.vehicle_plate ?? "",
            priority_label: prioLabel,
            transaction_code: s.transaction_code || "",
            pass_code: s.pass_code || "",
            scan_category: cat,
            scan_category_label: catLabel,
            signed_amount: signedAmt,
            amount_formatted: amtFmt,
            balance_before_formatted:
              s.balance_before !== null && s.balance_before !== undefined ? formatVND(s.balance_before) : "—",
            balance_after_formatted:
              s.balance_after !== null && s.balance_after !== undefined ? formatVND(s.balance_after) : "—",
            admin_name: s.admin_name || "Điều hành Trung tâm VeloPass",
          };
        })
        .filter((s) => {
          if (st && s.status !== st) return false;
          if (sType === "WALLET" && s.scan_category !== "WALLET") return false;
          if (sType === "MONTHLY_PASS" && s.scan_category !== "MONTHLY_PASS") return false;
          if (sType === "FAILED" && s.status === "SUCCESS") return false;
          if (sType && !["WALLET", "MONTHLY_PASS", "FAILED"].includes(sType)) {
            if (s.status === "SUCCESS" || (s.error_code || "").toUpperCase() !== sType) return false;
          }
          if (
            uq &&
            !(s.user_name || "").toLowerCase().includes(uq) &&
            !(s.username || "").toLowerCase().includes(uq) &&
            !(s.card_number || "").toLowerCase().includes(uq) &&
            !(s.vehicle_plate || "").toLowerCase().includes(uq) &&
            !(s.transaction_code || "").toLowerCase().includes(uq) &&
            !(s.pass_code || "").toLowerCase().includes(uq) &&
            !(s.message || "").toLowerCase().includes(uq)
          ) {
            return false;
          }
          if (dFrom && s.created_at < `${dFrom}T00:00:00Z`) return false;
          if (dTo && s.created_at > `${dTo}T23:59:59.999999Z`) return false;
          return true;
        });

      enriched.forEach((s) => {
        if (s.scan_category === "FAILED") failedCnt++;
        else if (s.scan_category === "MONTHLY_PASS") passCnt++;
        else walletCnt++;
      });

      return {
        scan_logs: enriched,
        summary: {
          total_count: enriched.length,
          wallet_success_count: walletCnt,
          monthly_pass_count: passCnt,
          failed_count: failedCnt,
        },
      };
    }

    if (path === "/api/admin/scan-logs" && method === "GET") {
      requireAdmin();
      return filterAndEnrichScanLogs();
    }

    if (path === "/api/admin/scan-logs/export" && method === "GET") {
      requireAdmin();
      const { scan_logs } = filterAndEnrichScanLogs();
      const rows = [
        [
          "ID Lượt quét",
          "Mã giao dịch lượt đi",
          "Trạng thái",
          "Phân loại lượt quét",
          "Mã lỗi",
          "Hành khách",
          "Username",
          "Biển số xe",
          "Đối tượng",
          "Mã thẻ",
          "Mã Vé Tháng",
          "Biến động ví (VNĐ)",
          "Phí hiển thị",
          "Số dư trước (VNĐ)",
          "Số dư sau (VNĐ)",
          "Chi tiết / Lý do",
          "Nhân viên / Cổng kiểm soát",
          "Thời gian (UTC)",
        ],
      ];
      scan_logs.forEach((r) => {
        rows.push([
          r.id,
          r.transaction_code || "",
          r.status,
          r.scan_category_label,
          r.error_code || "",
          r.user_name,
          r.username || "",
          r.vehicle_plate || "",
          r.priority_label || "",
          r.card_number || "",
          r.pass_code || "",
          r.signed_amount || 0,
          r.amount_formatted,
          r.balance_before ?? "",
          r.balance_after ?? "",
          r.message || "",
          r.admin_name || "Cổng kiểm soát",
          r.created_at,
        ]);
      });
      return { __rawResponse: csvResponse("velopass_nhat_ky_cong_quet.csv", rows) };
    }

    if (path === "/api/admin/topups" && method === "GET") {
      requireAdmin();
      const chan = q.get("channel") || "";
      const st = q.get("status") || "";
      const usr = (q.get("user") || "").toLowerCase();
      const list = db.topups
        .map((t) => decorateTopup(db, t))
        .filter((t) => {
          if (chan && t.topup_channel !== chan) return false;
          if (st && t.status !== st) return false;
          if (
            usr &&
            !t.transaction_code.toLowerCase().includes(usr) &&
            !t.transfer_content.toLowerCase().includes(usr) &&
            !t.username.toLowerCase().includes(usr) &&
            !t.user_name.toLowerCase().includes(usr)
          ) {
            return false;
          }
          return true;
        });
      return { topups: list };
    }

    const admTopupAct = path.match(/^\/api\/admin\/topups\/(\d+)\/(confirm|reject)$/);
    if (admTopupAct && method === "POST") {
      const adm = requireAdmin();
      const order = db.topups.find((t) => t.id === Number(admTopupAct[1]));
      if (!order) throw apiErr("NOT_FOUND", "Không tìm thấy đơn nạp.", 404);
      if (!["PENDING", "PROCESSING"].includes(order.status)) {
        throw apiErr("ALREADY_SETTLED", "Đơn nạp này đã được xử lý trước đó.", 409);
      }
      if (admTopupAct[2] === "confirm") {
        const res = settleTopupOrder(db, order, "MANUAL", body.bank_reference || txCode("MANUAL"), adm);
        return { balance_after: res.user.balance, card_status: "ACTIVE" };
      } else {
        order.status = "FAILED";
        order.note = body.reason || "Từ chối bởi Quản trị viên";
        order.updated_at = nowIso();
        saveDb(db);
        return { status: "FAILED" };
      }
    }

    if (path === "/api/admin/priority-categories" && method === "GET") {
      requireAdmin();
      const categories = db.priority_categories.map((c) => ({
        ...c,
        approved_users_count: db.users.filter(
          (u) => u.role === "USER" && u.priority_status === "APPROVED" && (u.priority_type || "").toUpperCase() === c.code
        ).length,
        linked_plans_count: db.pass_plans.filter((p) => (p.target_priority_types || []).includes(c.code)).length,
      }));
      return { categories };
    }

    if (path === "/api/admin/priority-categories" && method === "POST") {
      requireAdmin();
      const code = String(body.code || "")
        .trim()
        .toUpperCase()
        .replace(/[^A-Z0-9_]/g, "");
      if (!code) throw apiErr("INVALID_CODE", "Mã đối tượng ưu tiên không hợp lệ.", 400);
      if (body.id) {
        const existing = db.priority_categories.find((c) => c.id === Number(body.id));
        if (existing) {
          existing.code = code;
          existing.name = String(body.name || existing.name).trim();
          existing.description = String(body.description || "").trim();
          existing.is_active = body.is_active ? 1 : 0;
          existing.user_selectable = body.user_selectable ? 1 : 0;
          existing.updated_at = nowIso();
        }
      } else {
        db.priority_categories.push({
          id: ++db.seq.pcat,
          code,
          name: String(body.name || code).trim(),
          description: String(body.description || "").trim(),
          is_active: body.is_active ? 1 : 0,
          user_selectable: body.user_selectable ? 1 : 0,
          created_at: nowIso(),
          updated_at: nowIso(),
        });
      }
      saveDb(db);
      return { saved: true };
    }

    const delPcatMatch = path.match(/^\/api\/admin\/priority-categories\/(\d+)$/);
    if (delPcatMatch && method === "DELETE") {
      requireAdmin();
      db.priority_categories = db.priority_categories.filter((c) => c.id !== Number(delPcatMatch[1]));
      saveDb(db);
      return { deleted: true };
    }

    if (path === "/api/admin/priority-requests" && method === "GET") {
      requireAdmin();
      const st = q.get("status") || "";
      const labels = priorityLabelsMap(db);
      const list = db.priority_requests
        .filter((r) => !st || r.status === st)
        .map((r) => {
          const u = db.users.find((x) => x.id === r.user_id) || {};
          return {
            ...r,
            user_name: u.full_name || "Người dùng",
            username: u.username || "user",
            card_number: u.card_number || "",
            vehicle_plate: u.vehicle_plate || "",
            priority_label: labels[r.priority_type] || r.priority_type,
          };
        });
      return { priority_requests: list };
    }

    const revPrioMatch = path.match(/^\/api\/admin\/priority-requests\/(\d+)\/review$/);
    if (revPrioMatch && method === "POST") {
      requireAdmin();
      const r = db.priority_requests.find((x) => x.id === Number(revPrioMatch[1]));
      if (!r) throw apiErr("NOT_FOUND", "Không tìm thấy hồ sơ.", 404);
      const u = db.users.find((x) => x.id === r.user_id);
      const approve = String(body.action || "").toUpperCase() === "APPROVE";
      r.status = approve ? "APPROVED" : "REJECTED";
      r.admin_note = String(body.admin_note || "");
      if (u) {
        u.priority_status = r.status;
        if (approve) u.priority_type = r.priority_type;
      }
      saveDb(db);
      if (u) emitEvent("user", u.id, "priority_updated", { status: r.status, priority_type: u.priority_type });
      return { reviewed: true };
    }

    if (path === "/api/admin/users" && method === "GET") {
      requireAdmin();
      const search = (q.get("search") || "").toLowerCase();
      const st = q.get("status") || "";
      const fare = Number(db.system_settings.fare_amount);
      const labels = priorityLabelsMap(db);
      const users = db.users
        .filter((u) => u.role === "USER")
        .filter((u) => {
          if (st && u.status !== st) return false;
          if (
            search &&
            !u.username.toLowerCase().includes(search) &&
            !u.full_name.toLowerCase().includes(search) &&
            !u.email.toLowerCase().includes(search) &&
            !(u.card_number || "").toLowerCase().includes(search) &&
            !(u.vehicle_plate || "").toLowerCase().includes(search)
          ) {
            return false;
          }
          return true;
        })
        .map((u) => {
          const cSt = computeCardStatus(u, fare, Boolean(getActivePass(db, u.id)));
          const pCode = (u.priority_type || "NONE").toUpperCase();
          return {
            ...u,
            priority_label: labels[pCode] || pCode,
            balance_formatted: formatVND(u.balance),
            card_status: cSt,
            qr_enabled: cSt === "ACTIVE",
          };
        });
      return { users };
    }

    if (path === "/api/admin/users/export" && method === "GET") {
      requireAdmin();
      const rows = [
        [
          "user_id",
          "username",
          "full_name",
          "email",
          "phone",
          "vehicle_plate",
          "card_number",
          "balance_vnd",
          "priority_type",
          "priority_status",
          "priority_card_code",
          "priority_org",
        ],
      ];
      db.users
        .filter((u) => u.role === "USER")
        .forEach((u) => {
          rows.push([
            u.id,
            u.username,
            u.full_name,
            u.email,
            u.phone || "",
            u.vehicle_plate || "",
            u.card_number,
            u.balance,
            u.priority_type || "NONE",
            u.priority_status || "NONE",
            u.priority_card_code || "",
            u.priority_org || "",
          ]);
        });
      return { __rawResponse: csvResponse("velopass_users.csv", rows) };
    }

    if (path === "/api/admin/users/bulk-priority-csv" && method === "POST") {
      requireAdmin();
      const csvText = body._csvText || body.csv_content || "";
      const records = parseCsvText(csvText);
      let updated = 0;
      records.forEach((r) => {
        const uid = Number(r.user_id || r.id || 0);
        const uname = (r.username || "").toLowerCase();
        const email = (r.email || "").toLowerCase();
        const u = db.users.find(
          (x) =>
            x.role === "USER" &&
            ((uid && x.id === uid) ||
              (uname && x.username.toLowerCase() === uname) ||
              (email && x.email.toLowerCase() === email))
        );
        if (u && r.priority_type) {
          const pType = String(r.priority_type).trim().toUpperCase();
          u.priority_type = pType;
          u.priority_status = pType === "NONE" ? "NONE" : String(r.priority_status || "APPROVED").trim().toUpperCase();
          if (r.priority_card_code !== undefined) u.priority_card_code = r.priority_card_code;
          if (r.priority_org !== undefined) u.priority_org = r.priority_org;
          updated++;
        }
      });
      saveDb(db);
      return { updated_count: updated, skipped_count: Math.max(0, records.length - updated), errors: [] };
    }

    const userActMatch = path.match(/^\/api\/admin\/users\/(\d+)(?:\/([a-z-]+))?$/);
    if (userActMatch) {
      const adm = requireAdmin();
      const u = db.users.find((x) => x.id === Number(userActMatch[1]) && x.role === "USER");
      if (!u) throw apiErr("NOT_FOUND", "Không tìm thấy người dùng.", 404);
      const act = userActMatch[2] || "";
      const fare = Number(db.system_settings.fare_amount);
      const labels = priorityLabelsMap(db);

      if (!act && method === "GET") {
        const cSt = computeCardStatus(u, fare, Boolean(getActivePass(db, u.id)));
        const pCode = (u.priority_type || "NONE").toUpperCase();
        return {
          user: { ...u, priority_label: labels[pCode] || pCode },
          card: { card_number: u.card_number, status: cSt, qr_enabled: cSt === "ACTIVE" },
          wallet: {
            balance: u.balance,
            balance_formatted: formatVND(u.balance),
            total_topup_formatted: formatVND(u.total_topup || 0),
            total_spent_formatted: formatVND(u.total_spent || 0),
          },
          topups: db.topups.filter((t) => t.user_id === u.id).map((t) => decorateTopup(db, t)),
          usages: db.usages
            .filter((x) => x.user_id === u.id)
            .map((x) => ({
              ...x,
              amount_formatted: x.payment_method === "MONTHLY_PASS" ? "0 VNĐ" : `-${formatVND(x.amount)}`,
              balance_after_formatted: formatVND(x.balance_after),
            })),
        };
      }
      if (act === "suspend" && method === "POST") {
        u.status = "SUSPENDED";
        saveDb(db);
        emitEvent("user", u.id, "account_status_changed", { user_status: "SUSPENDED", reason: body.reason || "" });
        return { status: "SUSPENDED" };
      }
      if (act === "activate" && method === "POST") {
        u.status = "ACTIVE";
        u.wallet_status = "ACTIVE";
        saveDb(db);
        emitEvent("user", u.id, "account_status_changed", { user_status: "ACTIVE" });
        return { status: "ACTIVE" };
      }
      if (act === "priority" && method === "PUT") {
        u.priority_type = String(body.priority_type || "NONE").toUpperCase();
        u.priority_status = u.priority_type === "NONE" ? "NONE" : String(body.priority_status || "APPROVED").toUpperCase();
        u.priority_card_code = String(body.priority_card_code || "");
        u.priority_org = String(body.priority_org || "");
        saveDb(db);
        emitEvent("user", u.id, "priority_updated", { status: u.priority_status, priority_type: u.priority_type });
        return { ok: true };
      }
      if (act === "adjust-balance" && method === "POST") {
        const amt = Math.trunc(Number(body.amount || 0));
        const isCredit = body.direction === "CREDIT";
        if (!isCredit && u.balance < amt) throw apiErr("INSUFFICIENT_BALANCE", "Số dư người dùng không đủ để trừ.", 400);
        const before = Number(u.balance);
        u.balance = isCredit ? before + amt : before - amt;
        db.wallet_transactions.unshift({
          id: ++db.seq.ledger,
          transaction_code: txCode("ADJ"),
          user_id: u.id,
          transaction_type: isCredit ? "ADJUSTMENT_CREDIT" : "ADJUSTMENT_DEBIT",
          approval_mode: "MANUAL",
          amount: amt,
          signed_amount: isCredit ? amt : -amt,
          balance_before: before,
          balance_after: u.balance,
          admin_name: adm.full_name,
          description: `Điều chỉnh số dư [THỦ CÔNG] bởi Admin: ${body.reason || ""}`,
          created_at: nowIso(),
        });
        saveDb(db);
        return { balance_after: u.balance };
      }
    }

    if (path === "/api/admin/transactions" && method === "GET") {
      requireAdmin();
      const usr = (q.get("user") || "").toLowerCase();
      const mode = q.get("approval_mode") || "";
      const typ = q.get("type") || "";
      const list = db.wallet_transactions
        .map((l) => {
          const u = db.users.find((x) => x.id === l.user_id) || {};
          return {
            ...l,
            user_name: u.full_name || "Người dùng",
            username: u.username || "user",
            balance_before_formatted: formatVND(l.balance_before),
            balance_after_formatted: formatVND(l.balance_after),
            signed_amount_formatted: (l.signed_amount >= 0 ? "+" : "-") + formatVND(Math.abs(l.signed_amount)),
          };
        })
        .filter((t) => {
          if (mode && t.approval_mode !== mode) return false;
          if (typ && t.transaction_type !== typ) return false;
          if (
            usr &&
            !t.transaction_code.toLowerCase().includes(usr) &&
            !t.username.toLowerCase().includes(usr) &&
            !t.user_name.toLowerCase().includes(usr)
          ) {
            return false;
          }
          return true;
        });
      return { transactions: list };
    }

    if (path === "/api/admin/transactions/export" && method === "GET") {
      requireAdmin();
      const rows = [
        [
          "Mã giao dịch",
          "Người dùng",
          "Username",
          "Loại GD",
          "Cơ chế duyệt",
          "Biến động (VNĐ)",
          "Số dư trước",
          "Số dư sau",
          "Người xử lý",
          "Thời gian",
        ],
      ];
      db.wallet_transactions.forEach((t) => {
        const u = db.users.find((x) => x.id === t.user_id) || {};
        rows.push([
          t.transaction_code,
          u.full_name || "",
          u.username || "",
          t.transaction_type,
          t.approval_mode === "MANUAL" ? "THỦ CÔNG" : "TỰ ĐỘNG",
          t.signed_amount,
          t.balance_before,
          t.balance_after,
          t.admin_name || "Hệ thống tự động",
          t.created_at,
        ]);
      });
      return { __rawResponse: csvResponse("velopass_so_cai_giao_dich.csv", rows) };
    }

    if (path === "/api/admin/support" && method === "GET") {
      requireAdmin();
      return { support_requests: db.support_requests };
    }

    const supResMatch = path.match(/^\/api\/admin\/support\/(\d+)\/resolve$/);
    if (supResMatch && method === "POST") {
      requireAdmin();
      const s = db.support_requests.find((x) => x.id === Number(supResMatch[1]));
      if (s) {
        s.status = "RESOLVED";
        s.admin_note = String(body.admin_note || "");
      }
      saveDb(db);
      return { resolved: true };
    }

    if (path === "/api/admin/settings/bank" && method === "GET") {
      requireAdmin();
      return db.bank_settings;
    }

    if (path === "/api/admin/settings/bank" && method === "PUT") {
      requireAdmin();
      Object.assign(db.bank_settings, body, { updated_at: nowIso() });
      saveDb(db);
      return db.bank_settings;
    }

    if (path === "/api/admin/settings/system" && method === "GET") {
      requireAdmin();
      return {
        settings: db.system_settings,
        fare_history: db.fare_history.map((h) => ({
          ...h,
          old_fare_formatted: formatVND(h.old_fare),
          new_fare_formatted: formatVND(h.new_fare),
        })),
        webhook_configured: true,
        webhook_provider: "STATIC_DEMO_ENGINE",
      };
    }

    if (path === "/api/admin/settings/system" && method === "PUT") {
      requireAdmin();
      const qrTtl = Number(body.qr_ttl_seconds ?? db.system_settings.qr_ttl_seconds);
      if (qrTtl < 5 || qrTtl > 600) {
        throw apiErr("INVALID_TTL", "Thời hạn token QR phải từ 5 đến 600 giây.", 400);
      }
      const oldFare = Number(db.system_settings.fare_amount);
      const newFare = Number(body.fare_amount ?? oldFare);
      if (newFare !== oldFare) {
        db.fare_history.unshift({
          old_fare: oldFare,
          new_fare: newFare,
          reason: body.fare_change_reason || "Cập nhật giá vé",
          created_at: nowIso(),
        });
      }
      db.system_settings.fare_amount = newFare;
      db.system_settings.qr_ttl_seconds = qrTtl;
      db.system_settings.low_balance_threshold = Number(
        body.low_balance_threshold ?? db.system_settings.low_balance_threshold
      );
      db.system_settings.notifications_enabled = Number(body.notifications_enabled ?? 1);
      saveDb(db);
      return db.system_settings;
    }

    if (path === "/api/admin/audit-logs" && method === "GET") {
      requireAdmin();
      return { audit_logs: db.audit_logs };
    }

    if (path === "/api/admin/reconciliation" && method === "GET") {
      requireAdmin();
      const st = q.get("status") || "";
      const entries = db.reconcile_entries
        .filter((e) => !st || e.match_status === st)
        .map((e) => ({ ...e, amount_in_formatted: formatVND(e.amount_in) }));
      const counts = {};
      db.reconcile_entries.forEach((e) => {
        counts[e.match_status] = (counts[e.match_status] || 0) + 1;
      });
      return {
        sync_settings: db.bank_sync_settings,
        summary_counts: counts,
        entries,
        pending_topups: db.topups
          .filter((t) => ["PENDING", "PROCESSING"].includes(t.status))
          .map((t) => decorateTopup(db, t)),
      };
    }

    if (path === "/api/admin/reconciliation/settings" && method === "PUT") {
      requireAdmin();
      Object.assign(db.bank_sync_settings, body);
      saveDb(db);
      return db.bank_sync_settings;
    }

    if (path === "/api/admin/reconciliation/sync-now" && method === "POST") {
      requireAdmin();
      let approved = 0;
      db.topups
        .filter((t) => ["PENDING", "PROCESSING"].includes(t.status) && t.topup_channel === "AUTO")
        .forEach((t) => {
          settleTopupOrder(db, t, "AUTO", `SEPAY-${randHex(8)}`, null);
          approved++;
        });
      db.bank_sync_settings.last_synced_at = nowIso();
      db.bank_sync_settings.last_sync_status = "OK";
      db.bank_sync_settings.last_sync_message = `Đã đồng bộ thành công (${approved} đơn tự động khớp).`;
      saveDb(db);
      return { auto_approved: approved };
    }

    if (path === "/api/admin/reconciliation/import" && method === "POST") {
      requireAdmin();
      return { ingested: 0, auto_approved: 0 };
    }

    if (path === "/api/admin/pass-plans" && method === "GET") {
      requireAdmin();
      const plans = db.pass_plans.map((p) => ({
        ...p,
        price_formatted: formatVND(p.price),
      }));
      return { plans };
    }

    if (path === "/api/admin/pass-plans" && method === "POST") {
      requireAdmin();
      const audMode = String(body.audience_mode || "ALL").toUpperCase();
      const targets = Array.isArray(body.target_priority_types) ? body.target_priority_types : [];
      if (body.id) {
        const p = db.pass_plans.find((x) => x.id === Number(body.id));
        if (p) {
          Object.assign(p, {
            code: String(body.code || p.code).toUpperCase(),
            badge_text: body.badge_text || p.badge_text,
            name: body.name || p.name,
            price: Number(body.price || p.price),
            duration_days: Number(body.duration_days || p.duration_days),
            max_trips: body.max_trips ? Number(body.max_trips) : null,
            is_active: Number(body.is_active ?? 1),
            audience_mode: audMode,
            requires_priority: audMode === "PRIORITY_ONLY" ? 1 : 0,
            target_priority_types: targets,
            description: body.description || "",
            updated_at: nowIso(),
          });
        }
      } else {
        db.pass_plans.push({
          id: ++db.seq.plan,
          code: String(body.code || `PLAN_${randHex(4)}`).toUpperCase(),
          badge_text: body.badge_text || "GÓI VÉ MỚI",
          name: body.name || "Gói Vé Tháng Mới",
          price: Number(body.price || 50000),
          duration_days: Number(body.duration_days || 30),
          max_trips: body.max_trips ? Number(body.max_trips) : null,
          is_active: Number(body.is_active ?? 1),
          audience_mode: audMode,
          requires_priority: audMode === "PRIORITY_ONLY" ? 1 : 0,
          target_priority_types: targets,
          description: body.description || "",
          created_at: nowIso(),
          updated_at: nowIso(),
        });
      }
      saveDb(db);
      return { saved: true };
    }

    if (path === "/api/admin/passes" && method === "GET") {
      requireAdmin();
      const st = q.get("status") || "";
      const sq = (q.get("search") || "").toLowerCase();
      const passes = db.user_passes
        .map((p) => {
          const u = db.users.find((x) => x.id === p.user_id) || {};
          return {
            ...p,
            user_name: u.full_name || "Người dùng",
            username: u.username || "user",
            card_number: u.card_number || "",
            price_paid_formatted: formatVND(p.price_paid),
            trips_label: p.max_trips ? `${p.trips_used}/${p.max_trips} lượt` : `${p.trips_used} lượt (Không giới hạn)`,
          };
        })
        .filter((p) => {
          if (st && p.status !== st) return false;
          if (
            sq &&
            !p.pass_code.toLowerCase().includes(sq) &&
            !p.username.toLowerCase().includes(sq) &&
            !p.user_name.toLowerCase().includes(sq)
          ) {
            return false;
          }
          return true;
        });
      return { passes };
    }

    return {};
  }

  // --- Intercept window.fetch for all /api/* routes ---
  const origFetch = window.fetch.bind(window);
  window.fetch = async function staticInterceptFetch(input, init = {}) {
    const rawUrl = typeof input === "string" ? input : input.url;
    const u = new URL(rawUrl, window.location.origin);
    if (!u.pathname.includes("/api/")) {
      return origFetch(input, init);
    }
    const method = String(init.method || (typeof input === "object" && input.method) || "GET").toUpperCase();
    try {
      const data = await handleApiRequest(u, method, init.body);
      if (data && data.__rawResponse) return data.__rawResponse;
      return jsonResponse(200, { ok: true, data });
    } catch (err) {
      const status = err.status || 400;
      return jsonResponse(status, {
        ok: false,
        error: {
          code: err.code || "STATIC_ERROR",
          message: err.message || "Yêu cầu không thành công.",
          details: err.details || {},
        },
      });
    }
  };

  // --- Inject Convenient 1-Click Quick Demo Switcher Dock on GitHub Pages ---
  function mountQuickDemoBar() {
    const wrap = document.createElement("div");
    wrap.id = "vp-ghpages-demo-bar";
    wrap.innerHTML = `
      <style>
        #vp-ghpages-demo-bar {
          position: fixed;
          right: 14px;
          bottom: 76px;
          z-index: 9990;
          font-family: system-ui, -apple-system, sans-serif;
        }
        @media (min-width: 900px) {
          #vp-ghpages-demo-bar { bottom: 16px; }
        }
        .vp-demo-fab {
          background: linear-gradient(135deg, #0F172A, #0D9488);
          color: #fff;
          border: 1px solid rgba(255,255,255,0.22);
          border-radius: 999px;
          padding: 8px 14px;
          font-size: 12px;
          font-weight: 700;
          cursor: pointer;
          box-shadow: 0 8px 24px rgba(15, 23, 42, 0.32);
        }
        .vp-demo-menu {
          display: none;
          margin-bottom: 8px;
          background: #0F172A;
          color: #F8FAFC;
          padding: 12px;
          border-radius: 14px;
          width: 268px;
          box-shadow: 0 14px 34px rgba(15, 23, 42, 0.45);
          border: 1px solid rgba(148, 163, 184, 0.25);
        }
        #vp-ghpages-demo-bar.open .vp-demo-menu { display: block; }
        .vp-demo-menu h4 {
          margin: 0 0 4px;
          font-size: 12.5px;
          color: #5EEAD4;
        }
        .vp-demo-menu p {
          margin: 0 0 8px;
          font-size: 11px;
          color: #94A3B8;
          line-height: 1.35;
        }
        .vp-demo-btn {
          display: block;
          width: 100%;
          text-align: left;
          background: rgba(255,255,255,0.07);
          color: #F8FAFC;
          border: 1px solid rgba(255,255,255,0.12);
          border-radius: 8px;
          padding: 7px 10px;
          font-size: 12px;
          font-weight: 600;
          cursor: pointer;
          margin-bottom: 5px;
        }
        .vp-demo-btn:hover { background: rgba(20, 184, 166, 0.28); }
      </style>
      <div class="vp-demo-menu">
        <h4>Chuyển Nhanh Vai Trò (GitHub Pages)</h4>
        <p>Chạy 100% tĩnh trên trình duyệt. Mở 2 tab (User + Admin) hoặc quét QR từ điện thoại qua webcam máy tính!</p>
        <button type="button" class="vp-demo-btn" data-quick-uid="2">User Phổ Thông — Nguyễn Văn A (100k)</button>
        <button type="button" class="vp-demo-btn" data-quick-uid="3">User HSSV — Trần Minh Thư (Vé Tháng)</button>
        <button type="button" class="vp-demo-btn" data-quick-uid="4">User STAFF — Lê Hoàng Phúc</button>
        <button type="button" class="vp-demo-btn" data-quick-uid="1" style="border-color:#38BDF8;color:#7DD3FC;">Admin &amp; Máy Quét Camera QR</button>
        <button type="button" class="vp-demo-btn" id="vp-demo-reset-db" style="color:#FCA5A5;margin-bottom:0;">Khôi phục dữ liệu mẫu ban đầu</button>
      </div>
      <button type="button" class="vp-demo-fab" id="vp-demo-toggle">Chuyển nhanh User / Admin</button>
    `;
    document.body.appendChild(wrap);

    document.getElementById("vp-demo-toggle").onclick = () => wrap.classList.toggle("open");
    wrap.querySelectorAll("[data-quick-uid]").forEach((btn) => {
      btn.onclick = () => {
        const db = loadDb();
        const target = db.users.find((u) => u.id === Number(btn.dataset.quickUid));
        if (!target) return;
        setSession(target);
        window.location.href =
          target.role === "USER" ? window.__VP_ROUTE_URL__("/app") : window.__VP_ROUTE_URL__("/admin");
      };
    });
    document.getElementById("vp-demo-reset-db").onclick = () => {
      localStorage.removeItem(DB_KEY);
      localStorage.removeItem(SESSION_KEY);
      localStorage.removeItem(USED_CROSS_QR_KEY);
      window.location.href = window.__VP_ROUTE_URL__("/login");
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountQuickDemoBar);
  } else {
    mountQuickDemoBar();
  }
})();
