/**
 * Drop-in integration helper for your EXISTING EC2 order form (Single-Store & Multi-Tenant).
 * Do NOT build a new website or redesign your existing HTML form — attach this helper
 * and it automatically reads the client slug from <client>.mymedicals.in!
 *
 * Example:
 *   When a customer opens https://citycare.mymedicals.in, detectStoreSlugFromHost()
 *   returns "citycare", fetches safe store name/timings from /api/v1/citycare/public-info,
 *   and posts submissions to https://api.mymedicals.in/api/v1/citycare/orders/submit.
 */
(function (global) {
  function detectStoreSlugFromHost(rootDomain) {
    const host = (window.location.hostname || "").toLowerCase();
    const base = (rootDomain || "mymedicals.in").toLowerCase();
    if (host.endsWith("." + base)) {
      const prefix = host.slice(0, -(base.length + 1));
      if (prefix && prefix !== "www" && prefix !== "api") {
        return prefix;
      }
    }
    return null;
  }

  function attachSharmaOrderAutomation(config) {
    const form = document.querySelector(config.formSelector);
    if (!form) {
      console.error("[MyMedicalsAutomation] Form not found:", config.formSelector);
      return;
    }

    const slug = config.storeSlug || detectStoreSlugFromHost(config.rootDomain);
    const apiBase = (config.apiBaseUrl || "").replace(/\/$/, "");
    const resolvedSubmitUrl =
      config.apiEndpoint ||
      (apiBase && slug
        ? apiBase + "/api/v1/" + encodeURIComponent(slug) + "/orders/submit"
        : apiBase + "/api/v1/orders/submit");

    // Optionally populate existing store name / timings elements from <slug>.mymedicals.in
    if (apiBase && slug && typeof config.onStoreLoaded === "function") {
      fetch(apiBase + "/api/v1/" + encodeURIComponent(slug) + "/public-info")
        .then((r) => (r.ok ? r.json() : Promise.reject(new Error("Store not active"))))
        .then((info) => config.onStoreLoaded(info))
        .catch((err) => console.warn("[MyMedicalsAutomation] Store lookup failed:", err));
    }

    const map = config.fieldMap || {};
    form.addEventListener("submit", async function (event) {
      event.preventDefault();

      const submitBtn = form.querySelector('[type="submit"]');
      if (submitBtn) submitBtn.disabled = true;

      try {
        const raw = new FormData(form);
        const payload = new FormData();

        payload.append("full_name", (raw.get(map.fullName || "full_name") || "").toString().trim());
        payload.append(
          "mobile_number",
          (raw.get(map.mobileNumber || "mobile_number") || "").toString().trim()
        );
        payload.append(
          "fulfillment_type",
          (raw.get(map.fulfillmentType || "fulfillment_type") || "store_pickup").toString().trim()
        );

        const address = (raw.get(map.deliveryAddress || "delivery_address") || "").toString().trim();
        if (address) {
          payload.append("delivery_address", address);
        }

        const fileInputName = map.prescriptionFile || "prescription";
        const file = raw.get(fileInputName);
        if (!file || !(file instanceof File) || file.size === 0) {
          throw new Error("Please attach a prescription image or PDF.");
        }
        payload.append("prescription", file, file.name);

        const response = await fetch(resolvedSubmitUrl, {
          method: "POST",
          body: payload,
        });

        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(data.detail || "Unable to submit order.");
        }

        if (typeof config.onSuccess === "function") {
          config.onSuccess(data);
        }
      } catch (err) {
        if (typeof config.onError === "function") {
          config.onError(err);
        } else {
          console.error("[MyMedicalsAutomation]", err);
        }
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }

  global.detectStoreSlugFromHost = detectStoreSlugFromHost;
  global.attachOrderAutomation = attachSharmaOrderAutomation;
  global.attachSharmaOrderAutomation = attachSharmaOrderAutomation;
})(window);
