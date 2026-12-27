/**
 * Google Sheets Apps Script — Pharmacist Verification Trigger for Sharma Medical.
 *
 * Setup:
 * 1. Open your Orders Google Sheet -> Extensions -> Apps Script.
 * 2. Paste this script and set Script Properties:
 *      - API_BASE_URL (e.g., https://api.sharmamedical.example.com)
 *      - SHEETS_WEBHOOK_SECRET (matching SHEETS_WEBHOOK_SECRET in your EC2 .env)
 * 3. Reload the Sheet. A custom "Sharma Medical" menu appears for the pharmacist.
 *
 * Expected columns (matches app/services/sheets.py SHEET_HEADERS):
 *   A: Order ID
 *   H: Status
 *   I: Stock Verified ("YES")
 *   J: Medicines Details
 *   K: Final Bill (INR)
 *   L: Pharmacist Name
 *   P: Notes / Rejection Reason
 */

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("Sharma Medical")
    .addItem("Confirm Selected Order (Send Payment Link)", "confirmSelectedOrder")
    .addItem("Reject Selected Order", "rejectSelectedOrder")
    .addSeparator()
    .addItem("Mark Ready for Pickup", "markReadyForPickup")
    .addItem("Mark Out for Delivery", "markOutForDelivery")
    .addItem("Mark Completed", "markCompleted")
    .addToUi();
}

function _getSelectedOrderRow() {
  const sheet = SpreadsheetApp.getActiveSpreadsheet().getActiveSheet();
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
    throw new Error("Set Script Property API_BASE_URL first.");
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
