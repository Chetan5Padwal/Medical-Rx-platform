/**
 * MyMedicals Multi-Tenant Google Sheets Automation & Daily Order Register
 *
 * Attach one separate Google Sheet per medical store client:
 * 1. Create a blank Google Sheet for the client (e.g. "CityCare Pharmacy — Daily Orders").
 * 2. Share the Sheet (Editor access) with your Google Service Account email
 *    (found inside google-service-account.json as "client_email").
 * 3. Open Extensions -> Apps Script, paste this file, and Save.
 * 4. Go to Project Settings (gear icon) -> Script Properties -> Add:
 *      - API_BASE_URL           : https://api.mymedicals.in
 *      - STORE_SLUG             : <client_slug>   (e.g. citycare)
 *      - SHEETS_WEBHOOK_SECRET  : <mm_sht_...>    (returned when onboarding the client)
 * 5. Reload the Sheet -> click menu "MyMedicals Orders" -> "Setup Sheet & Daily Summary".
 *
 * Column layout (matches app/services/sheets.py SHEET_HEADERS):
 *   A: Order ID                 I: Stock Verified ("YES"/"NO")
 *   B: Created At (IST)         J: Medicines Details
 *   C: Customer Name            K: Final Bill (INR)
 *   D: Mobile Number            L: Pharmacist Name
 *   E: Fulfillment              M: Payment Status
 *   F: Delivery Address         N: Payment Link
 *   G: Prescription File        O: Payment Ref
 *   H: Status                   P: Notes / Rejection Reason
 */

const ORDERS_SHEET_NAME = "Orders";
const DAILY_SUMMARY_SHEET_NAME = "Daily Summary";

const ORDER_HEADERS = [
  "Order ID",
  "Created At (IST)",
  "Customer Name",
  "Mobile Number",
  "Fulfillment",
  "Delivery Address",
  "Prescription File",
  "Status",
  "Stock Verified",
  "Medicines Details",
  "Final Bill (INR)",
  "Pharmacist Name",
  "Payment Status",
  "Payment Link",
  "Payment Ref",
  "Notes / Rejection Reason",
];

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("MyMedicals Orders")
    .addItem("Confirm Selected Order (Send Payment Link)", "confirmSelectedOrder")
    .addItem("Reject Selected Order", "rejectSelectedOrder")
    .addSeparator()
    .addItem("Mark Ready for Pickup", "markReadyForPickup")
    .addItem("Mark Out for Delivery", "markOutForDelivery")
    .addItem("Mark Completed", "markCompleted")
    .addSeparator()
    .addItem("Setup Sheet & Daily Summary", "setupClientOrderSheet")
    .addItem("Check API Configuration", "checkConfiguration")
    .addToUi();
}

/**
 * One-click initializer for each new client's Google Sheet:
 * - Formats the `Orders` tab with headers, filters, validation, and status colors
 * - Creates a live `Daily Summary` tab that aggregates daily order counts & revenue
 */
function setupClientOrderSheet() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const ui = SpreadsheetApp.getUi();

  // 1. Setup Orders tab
  let ordersSheet = ss.getSheetByName(ORDERS_SHEET_NAME);
  if (!ordersSheet) {
    const firstSheet = ss.getSheets()[0];
    if (firstSheet && firstSheet.getLastRow() === 0) {
      firstSheet.setName(ORDERS_SHEET_NAME);
      ordersSheet = firstSheet;
    } else {
      ordersSheet = ss.insertSheet(ORDERS_SHEET_NAME);
    }
  }

  const headerRange = ordersSheet.getRange(1, 1, 1, ORDER_HEADERS.length);
  headerRange.setValues([ORDER_HEADERS]);
  headerRange
    .setBackground("#0f766e")
    .setFontColor("#ffffff")
    .setFontWeight("bold")
    .setHorizontalAlignment("center");
  ordersSheet.setFrozenRows(1);

  if (!ordersSheet.getFilter()) {
    ordersSheet.getRange(1, 1, Math.max(ordersSheet.getMaxRows(), 2), ORDER_HEADERS.length).createFilter();
  }

  // Format Final Bill column (K) as INR and Stock Verified (I) dropdown
  ordersSheet.getRange("K2:K1000").setNumberFormat("₹#,##0.00");
  const stockRule = SpreadsheetApp.newDataValidation()
    .requireValueInList(["YES", "NO"], true)
    .setAllowInvalid(false)
    .build();
  ordersSheet.getRange("I2:I1000").setDataValidation(stockRule);

  // Status conditional formatting (Column H)
  const statusRange = ordersSheet.getRange("H2:H1000");
  const statusColors = [
    ["PENDING_VERIFICATION", "#fef3c7", "#92400e"],
    ["AWAITING_PAYMENT", "#dbeafe", "#1e40af"],
    ["PAID", "#d1fae5", "#065f46"],
    ["READY_FOR_PICKUP", "#ccfbf1", "#115e59"],
    ["OUT_FOR_DELIVERY", "#e0e7ff", "#3730a3"],
    ["COMPLETED", "#bbf7d0", "#14532d"],
    ["REJECTED", "#fee2e2", "#991b1b"],
  ];
  const rules = statusColors.map(([label, bg, fg]) =>
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextEqualTo(label)
      .setBackground(bg)
      .setFontColor(fg)
      .setBold(true)
      .setRanges([statusRange])
      .build()
  );
  ordersSheet.setConditionalFormatRules(rules);

  // Helpful column widths
  const widths = [175, 155, 160, 125, 115, 220, 165, 175, 105, 230, 120, 145, 120, 210, 150, 220];
  widths.forEach((w, idx) => ordersSheet.setColumnWidth(idx + 1, w));

  // 2. Setup live Daily Summary tab
  let summarySheet = ss.getSheetByName(DAILY_SUMMARY_SHEET_NAME);
  if (!summarySheet) {
    summarySheet = ss.insertSheet(DAILY_SUMMARY_SHEET_NAME);
  }
  summarySheet.clear();

  summarySheet.getRange("A1:G1").merge().setValue("Daily Order & Revenue Register (Auto-Updated)");
  summarySheet
    .getRange("A1:G1")
    .setBackground("#115e59")
    .setFontColor("#ffffff")
    .setFontSize(13)
    .setFontWeight("bold");

  // Top KPI strip (Row 2-3)
  summarySheet.getRange("A2:E2").setValues([
    ["Today's Orders", "Today's Paid Revenue (INR)", "Pending Verification", "Awaiting Payment", "Total Paid Revenue (All Time)"],
  ]).setFontWeight("bold").setBackground("#f0fdfa").setFontColor("#115e59");

  summarySheet.getRange("A3").setFormula(
    '=COUNTIFS(Orders!B2:B, TEXT(TODAY(),"yyyy-mm-dd")&"*")'
  );
  summarySheet.getRange("B3").setFormula(
    '=SUMIFS(Orders!K2:K, Orders!B2:B, TEXT(TODAY(),"yyyy-mm-dd")&"*", Orders!M2:M, "PAID")'
  ).setNumberFormat("₹#,##0.00");
  summarySheet.getRange("C3").setFormula(
    '=COUNTIF(Orders!H2:H, "PENDING_VERIFICATION")'
  );
  summarySheet.getRange("D3").setFormula(
    '=COUNTIF(Orders!H2:H, "AWAITING_PAYMENT")'
  );
  summarySheet.getRange("E3").setFormula(
    '=SUMIFS(Orders!K2:K, Orders!M2:M, "PAID")'
  ).setNumberFormat("₹#,##0.00");
  summarySheet.getRange("A3:E3").setFontSize(13).setFontWeight("bold");

  // Daily breakdown table headers (Row 5)
  const summaryHeaders = [
    "Date (IST)",
    "Total Orders",
    "Pending",
    "Awaiting Payment",
    "Paid / Delivered",
    "Rejected",
    "Paid Revenue (INR)",
  ];
  summarySheet.getRange("A5:G5").setValues([summaryHeaders])
    .setBackground("#0f766e")
    .setFontColor("#ffffff")
    .setFontWeight("bold");
  summarySheet.setFrozenRows(5);

  // Dynamic unique dates (newest first) in A6
  summarySheet.getRange("A6").setFormula(
    '=IFERROR(SORT(UNIQUE(FILTER(LEFT(Orders!B2:B, 10), Orders!B2:B<>"")), 1, FALSE), "")'
  );

  // Per-date metrics for up to 365 days
  const formulaRows = [];
  for (let r = 6; r <= 370; r++) {
    formulaRows.push([
      `=IF(A${r}="","",COUNTIFS(Orders!$B$2:$B, A${r}&"*"))`,
      `=IF(A${r}="","",COUNTIFS(Orders!$B$2:$B, A${r}&"*", Orders!$H$2:$H, "PENDING_VERIFICATION"))`,
      `=IF(A${r}="","",COUNTIFS(Orders!$B$2:$B, A${r}&"*", Orders!$H$2:$H, "AWAITING_PAYMENT"))`,
      `=IF(A${r}="","",COUNTIFS(Orders!$B$2:$B, A${r}&"*", Orders!$M$2:$M, "PAID"))`,
      `=IF(A${r}="","",COUNTIFS(Orders!$B$2:$B, A${r}&"*", Orders!$H$2:$H, "REJECTED"))`,
      `=IF(A${r}="","",SUMIFS(Orders!$K$2:$K, Orders!$B$2:$B, A${r}&"*", Orders!$M$2:$M, "PAID"))`,
    ]);
  }
  summarySheet.getRange(6, 2, formulaRows.length, 6).setFormulas(formulaRows);
  summarySheet.getRange("G6:G370").setNumberFormat("₹#,##0.00");
  [130, 120, 110, 145, 135, 110, 165].forEach((w, idx) => summarySheet.setColumnWidth(idx + 1, w));

  ui.alert(
    "Setup Complete",
    'Created formatted "Orders" tab and live "Daily Summary" tab.\n\n' +
      "Next: Share this Sheet (Editor) with your Google Service Account email and set Script Properties (API_BASE_URL, STORE_SLUG, SHEETS_WEBHOOK_SECRET).",
    ui.ButtonSet.OK
  );
}

function checkConfiguration() {
  const ui = SpreadsheetApp.getUi();
  const props = PropertiesService.getScriptProperties();
  const baseUrl = props.getProperty("API_BASE_URL") || "(NOT SET)";
  const storeSlug = props.getProperty("STORE_SLUG") || "(NOT SET)";
  const hasSecret = props.getProperty("SHEETS_WEBHOOK_SECRET") ? "SET (hidden)" : "(NOT SET)";
  ui.alert(
    "MyMedicals Sheet Configuration",
    `API_BASE_URL: ${baseUrl}\nSTORE_SLUG: ${storeSlug}\nSHEETS_WEBHOOK_SECRET: ${hasSecret}\nSpreadsheet ID: ${SpreadsheetApp.getActiveSpreadsheet().getId()}`,
    ui.ButtonSet.OK
  );
}

function _getSelectedOrderRow() {
  const sheet = SpreadsheetApp.getActiveSpreadsheet().getActiveSheet();
  if (sheet.getName() !== ORDERS_SHEET_NAME) {
    throw new Error(`Switch to the "${ORDERS_SHEET_NAME}" tab and select an order row first.`);
  }
  const row = sheet.getActiveCell().getRow();
  if (row < 2) {
    throw new Error("Select an order row (row 2 or below).");
  }
  const values = sheet.getRange(row, 1, 1, 16).getValues()[0];
  return {
    row,
    orderId: String(values[0] || "").trim(),
    stockVerified: String(values[8] || "").trim().toUpperCase() === "YES",
    medicinesDetails: String(values[9] || "").trim(),
    finalBillAmount: values[10],
    pharmacistName: String(values[11] || "").trim(),
    notes: String(values[15] || "").trim(),
  };
}

function _callPharmacistWebhook(payload) {
  const props = PropertiesService.getScriptProperties();
  const baseUrl = (props.getProperty("API_BASE_URL") || "").replace(/\/$/, "");
  const storeSlug = (props.getProperty("STORE_SLUG") || "").trim();
  const secret = props.getProperty("SHEETS_WEBHOOK_SECRET") || "";
  if (!baseUrl) {
    throw new Error("Set Script Property API_BASE_URL first (e.g. https://api.mymedicals.in).");
  }
  if (!secret) {
    throw new Error("Set Script Property SHEETS_WEBHOOK_SECRET first.");
  }

  const endpoint = storeSlug
    ? baseUrl + "/webhooks/sheets/" + encodeURIComponent(storeSlug) + "/pharmacist-action"
    : baseUrl + "/webhooks/sheets/pharmacist-action";

  const response = UrlFetchApp.fetch(endpoint, {
    method: "post",
    contentType: "application/json",
    headers: { "X-Sheets-Webhook-Secret": secret },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,
  });

  const code = response.getResponseCode();
  const body = response.getContentText();
  if (code < 200 || code >= 300) {
    throw new Error("Backend error (" + code + "): " + body);
  }
  return JSON.parse(body);
}

function confirmSelectedOrder() {
  const ui = SpreadsheetApp.getUi();
  try {
    const data = _getSelectedOrderRow();
    if (!data.orderId) throw new Error("Order ID in column A is empty.");
    if (!data.pharmacistName) throw new Error("Enter Pharmacist Name in column L.");
    if (!data.stockVerified) throw new Error('Set Stock Verified (column I) to "YES" first.');
    if (!data.medicinesDetails) throw new Error("Enter Medicines Details in column J.");
    if (!data.finalBillAmount || Number(data.finalBillAmount) <= 0) {
      throw new Error("Enter a valid Final Bill (INR) in column K.");
    }

    const confirm = ui.alert(
      "Confirm Order " + data.orderId,
      "Send WhatsApp payment request of Rs. " + data.finalBillAmount + "?",
      ui.ButtonSet.YES_NO
    );
    if (confirm !== ui.Button.YES) return;

    const res = _callPharmacistWebhook({
      order_id: data.orderId,
      action: "confirm",
      pharmacist_name: data.pharmacistName,
      stock_verified: true,
      medicines_details: data.medicinesDetails,
      final_bill_amount: Number(data.finalBillAmount),
      notes: data.notes || null,
    });
    ui.alert("Confirmed! Payment link sent: " + (res.payment_link_url || ""));
  } catch (err) {
    ui.alert("Error: " + err.message);
  }
}

function rejectSelectedOrder() {
  const ui = SpreadsheetApp.getUi();
  try {
    const data = _getSelectedOrderRow();
    if (!data.orderId || !data.pharmacistName || !data.notes) {
      throw new Error("Fill Order ID (A), Pharmacist Name (L), and Rejection Reason (P).");
    }
    _callPharmacistWebhook({
      order_id: data.orderId,
      action: "reject",
      pharmacist_name: data.pharmacistName,
      rejection_reason: data.notes,
    });
    ui.alert("Order " + data.orderId + " rejected and customer notified.");
  } catch (err) {
    ui.alert("Error: " + err.message);
  }
}

function _updateStatus(actionName) {
  const ui = SpreadsheetApp.getUi();
  try {
    const data = _getSelectedOrderRow();
    if (!data.orderId || !data.pharmacistName) {
      throw new Error("Fill Order ID (A) and Pharmacist Name (L).");
    }
    _callPharmacistWebhook({
      order_id: data.orderId,
      action: actionName,
      pharmacist_name: data.pharmacistName,
      notes: data.notes || null,
    });
    ui.alert("Order " + data.orderId + " updated to " + actionName + " and customer notified.");
  } catch (err) {
    ui.alert("Error: " + err.message);
  }
}

function markReadyForPickup() {
  _updateStatus("ready_for_pickup");
}

function markOutForDelivery() {
  _updateStatus("out_for_delivery");
}

function markCompleted() {
  _updateStatus("completed");
}
