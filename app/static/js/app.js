document.addEventListener("DOMContentLoaded", function () {
  // Mobile sidebar toggle
  const toggleBtn = document.getElementById("sidebarToggle");
  const sidebar = document.getElementById("mgSidebar");
  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener("click", function () {
      sidebar.classList.toggle("open");
    });
  }

  // Loading state for action forms
  document.querySelectorAll("form[data-loading]").forEach(function (form) {
    form.addEventListener("submit", function () {
      const btn = form.querySelector('button[type="submit"]');
      if (btn && !btn.disabled) {
        btn.dataset.originalText = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML =
          '<span class="spinner-border spinner-border-sm me-1" role="status"></span>Processing...';
      }
    });
  });

  // Batch Detail Modal Loader
  const batchModalEl = document.getElementById("batchDetailModal");
  if (batchModalEl) {
    const batchBody = document.getElementById("batchDetailBody");
    document.querySelectorAll("[data-batch-id]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const batchId = btn.getAttribute("data-batch-id");
        batchBody.innerHTML =
          '<div class="text-center py-4"><div class="spinner-border text-primary"></div><div class="mt-2 text-muted small">Loading batch details...</div></div>';
        fetch("/api/batches/" + encodeURIComponent(batchId))
          .then((r) => r.json())
          .then((d) => {
            const badge = d.is_usable
              ? '<span class="badge-risk badge-low">Usable</span>'
              : '<span class="badge-risk badge-critical">Expired / Quarantined</span>';
            batchBody.innerHTML = `
              <div class="d-flex justify-content-between align-items-center mb-3">
                <div>
                  <h6 class="mb-0 fw-bold">${escapeHtml(d.batch_number)}</h6>
                  <small class="text-muted">${escapeHtml(d.medicine)}</small>
                </div>
                ${badge}
              </div>
              <table class="table table-sm mb-0">
                <tr><th class="text-muted">Facility</th><td>${escapeHtml(d.facility)}</td></tr>
                <tr><th class="text-muted">Current Quantity</th><td class="fw-semibold">${d.quantity} ${escapeHtml(d.unit)} (initial: ${d.initial_quantity})</td></tr>
                <tr><th class="text-muted">Manufacture Date</th><td>${escapeHtml(d.manufacture_date)}</td></tr>
                <tr><th class="text-muted">Expiry Date</th><td>${escapeHtml(d.expiry_date)} (${d.days_to_expiry} days)</td></tr>
                <tr><th class="text-muted">Received Date</th><td>${escapeHtml(d.received_date)}</td></tr>
                <tr><th class="text-muted">Supplier</th><td>${escapeHtml(d.supplier_name)}</td></tr>
                <tr><th class="text-muted">Estimated Value</th><td>$${Number(d.total_value).toFixed(2)} ($${Number(d.unit_cost).toFixed(2)}/unit)</td></tr>
                <tr><th class="text-muted">Notes</th><td>${escapeHtml(d.notes || "—")}</td></tr>
              </table>
            `;
          })
          .catch(() => {
            batchBody.innerHTML = '<div class="alert alert-danger mb-0">Failed to load batch details.</div>';
          });
      });
    });
  }

  // Generic Confirmation Modal for Proposal/Procurement status actions
  const confirmModalEl = document.getElementById("actionConfirmModal");
  if (confirmModalEl) {
    const confirmForm = document.getElementById("actionConfirmForm");
    const confirmTitle = document.getElementById("actionConfirmTitle");
    const confirmMessage = document.getElementById("actionConfirmMessage");
    const confirmStatusInput = document.getElementById("actionConfirmStatus");
    const confirmBtn = document.getElementById("actionConfirmSubmit");

    document.querySelectorAll("[data-confirm-action]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        confirmForm.setAttribute("action", btn.getAttribute("data-action-url"));
        confirmStatusInput.value = btn.getAttribute("data-status");
        confirmTitle.textContent = btn.getAttribute("data-title") || "Confirm Action";
        confirmMessage.textContent = btn.getAttribute("data-message") || "Are you sure you want to proceed?";
        confirmBtn.className = "btn " + (btn.getAttribute("data-btn-class") || "btn-primary");
        confirmBtn.textContent = btn.getAttribute("data-btn-text") || "Confirm";
      });
    });
  }

  // Dashboard Charts
  const riskCanvas = document.getElementById("riskDistributionChart");
  const facilityCanvas = document.getElementById("facilityStockDemandChart");
  const expiryCanvas = document.getElementById("expiryHorizonChart");

  if ((riskCanvas || facilityCanvas || expiryCanvas) && typeof Chart !== "undefined") {
    fetch("/api/dashboard-charts")
      .then((r) => r.json())
      .then((data) => {
        if (riskCanvas) {
          new Chart(riskCanvas, {
            type: "doughnut",
            data: {
              labels: ["Critical", "High", "Medium", "Low"],
              datasets: [
                {
                  data: [
                    data.risk_counts.Critical,
                    data.risk_counts.High,
                    data.risk_counts.Medium,
                    data.risk_counts.Low,
                  ],
                  backgroundColor: ["#dc2626", "#ea580c", "#d97706", "#059669"],
                  borderWidth: 2,
                  borderColor: "#ffffff",
                },
              ],
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              plugins: {
                legend: { position: "bottom" },
              },
              cutout: "62%",
            },
          });
        }

        if (facilityCanvas) {
          new Chart(facilityCanvas, {
            type: "bar",
            data: {
              labels: data.facility_labels,
              datasets: [
                {
                  label: "Usable Stock (Units)",
                  data: data.facility_usable_stock,
                  backgroundColor: "#0c2240",
                  borderRadius: 6,
                  yAxisID: "y",
                },
                {
                  label: "Total Daily Demand (Units/Day)",
                  data: data.facility_daily_demand,
                  backgroundColor: "#0d9488",
                  borderRadius: 6,
                  yAxisID: "y1",
                },
              ],
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              scales: {
                y: {
                  beginAtZero: true,
                  position: "left",
                  title: { display: true, text: "Usable Units" },
                },
                y1: {
                  beginAtZero: true,
                  position: "right",
                  grid: { drawOnChartArea: false },
                  title: { display: true, text: "Daily Demand" },
                },
              },
              plugins: {
                legend: { position: "bottom" },
              },
            },
          });
        }

        if (expiryCanvas) {
          new Chart(expiryCanvas, {
            type: "bar",
            data: {
              labels: Object.keys(data.expiry_buckets),
              datasets: [
                {
                  label: "Batches",
                  data: Object.values(data.expiry_buckets),
                  backgroundColor: ["#991b1b", "#dc2626", "#ea580c", "#d97706", "#0d9488"],
                  borderRadius: 6,
                },
              ],
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              plugins: { legend: { display: false } },
              scales: {
                y: { beginAtZero: true, ticks: { stepSize: 1 } },
              },
            },
          });
        }
      });
  }

  // Medicine Detail Consumption Chart
  const medChartEl = document.getElementById("medicineConsumptionChart");
  if (medChartEl && typeof Chart !== "undefined") {
    const medId = medChartEl.getAttribute("data-medicine-id");
    const palette = ["#1d6fe8", "#0d9488", "#ea580c", "#7c3aed", "#0c2240"];
    fetch("/api/medicine/" + encodeURIComponent(medId) + "/chart")
      .then((r) => r.json())
      .then((data) => {
        if (!data.labels || !data.labels.length) return;
        new Chart(medChartEl, {
          type: "line",
          data: {
            labels: data.labels,
            datasets: data.datasets.map((ds, i) => ({
              label: ds.label,
              data: ds.data,
              borderColor: palette[i % palette.length],
              backgroundColor: "transparent",
              tension: 0.25,
              borderWidth: 2,
              pointRadius: 2,
            })),
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { position: "bottom" } },
            scales: {
              y: { beginAtZero: true, title: { display: true, text: "Daily Units Consumed" } },
            },
          },
        });
      });
  }
});

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}
