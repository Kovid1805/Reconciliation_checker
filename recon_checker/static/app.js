(() => {
  "use strict";

  const ALL_CONTROLS = ["C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8"];
  const DEFAULT_CRITICAL = new Set(["C2", "C3", "C4", "C6", "C7", "C8"]);

  const state = {
    staticMode: false,
    browserHistory: [],
    useSample: false,
    sampleVariant: "clean",
    sourceFile: null,
    targetFile: null,
    configMode: "builder",
    criticalControls: new Set(DEFAULT_CRITICAL),
    activeTab: "amount_mismatches",
    rootCauseFilter: "ALL",
    searchText: "",
    page: 1,
    pageSize: 25,
    currentRun: null,
    baseYamlTemplate: "",
    columnMappings: { source: {}, target: {} },
  };

  const el = (id) => document.getElementById(id);

  function fmtInt(v) {
    return Number(v || 0).toLocaleString("en-US");
  }

  function fmtAmt(v, decimals = 2) {
    return Number(v || 0).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  function fmtSigned(v, decimals = 4) {
    const n = Number(v || 0);
    const sign = n >= 0 ? "+" : "-";
    return `${sign}${Math.abs(n).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })}`;
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function statusPill(val) {
    const upper = String(val || "").toUpperCase();
    let cls = "pill-muted";
    if (["PASS", "MATCHED", "WITHIN_TOLERANCE"].includes(upper)) cls = "pill-pass";
    else if (["WARNING", "DUPLICATE_AFFECTED", "ADVISORY"].includes(upper)) cls = "pill-warn";
    else if ([
      "FAIL",
      "TRUE_MISMATCH",
      "AMOUNT_MISMATCH",
      "AMOUNT_UNPARSEABLE",
      "UNPARSEABLE_AMOUNT",
      "MISSING_IN_TARGET",
      "MISSING_IN_SOURCE",
      "NULL_KEY",
      "INVALID_AMOUNT",
      "NULL_KEY; INVALID_AMOUNT",
      "CRITICAL",
    ].includes(upper)) {
      cls = upper === "CRITICAL" ? "pill-muted" : "pill-fail";
    }
    return `<span class="pill ${cls}">${escapeHtml(val)}</span>`;
  }

  function renderCriticalButtons() {
    const container = el("criticalControlsGroup");
    container.innerHTML = ALL_CONTROLS.map((id) => {
      const active = state.criticalControls.has(id) ? "active" : "";
      return `<button type="button" class="crit-pill ${active}" data-cid="${id}">${id}</button>`;
    }).join("");
    container.querySelectorAll(".crit-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cid = btn.dataset.cid;
        if (state.criticalControls.has(cid)) state.criticalControls.delete(cid);
        else state.criticalControls.add(cid);
        renderCriticalButtons();
        syncBuilderToYaml();
      });
    });
  }

  function buildYamlFromBuilder() {
    const keys = el("cfgKeys").value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const amtSrc = el("cfgAmtSrc").value.trim() || "amount";
    const amtTgt = el("cfgAmtTgt").value.trim() || "amount";
    const dtSrc = el("cfgDateSrc").value.trim();
    const dtTgt = el("cfgDateTgt").value.trim();
    const tol = parseFloat(el("cfgTolerance").value || "0.01");
    const dec = el("cfgDecSep").value || ".";
    const thou = el("cfgThouSep").value || ",";
    const maxUnm = el("cfgMaxUnmatched").value.trim();
    const maxMis = el("cfgMaxMismatch").value.trim();

    const lines = ["keys:"];
    (keys.length ? keys : ["transaction_id"]).forEach((k) => lines.push(`  - ${k}`));
    lines.push("", "amount_column:", `  source: ${amtSrc}`, `  target: ${amtTgt}`);

    if (dtSrc || dtTgt) {
      lines.push("", "date_column:");
      if (dtSrc) lines.push(`  source: ${dtSrc}`);
      if (dtTgt) lines.push(`  target: ${dtTgt}`);
    }

    lines.push(
      "",
      `tolerance: ${Number.isFinite(tol) ? tol : 0.01}`,
      "case_mode: upper",
      `decimal_separator: "${dec}"`,
      `thousands_separator: "${thou}"`,
      "chunk_size: 250000"
    );

    if (maxUnm !== "") lines.push(`max_unmatched_pct: ${parseFloat(maxUnm)}`);
    if (maxMis !== "") lines.push(`max_mismatch_pct: ${parseFloat(maxMis)}`);

    const srcMap = state.columnMappings.source || {};
    const tgtMap = state.columnMappings.target || {};
    if (Object.keys(srcMap).length || Object.keys(tgtMap).length) {
      lines.push("", "column_mappings:");
      if (Object.keys(srcMap).length) {
        lines.push("  source:");
        Object.entries(srcMap).forEach(([k, v]) => lines.push(`    ${k}: ${v}`));
      }
      if (Object.keys(tgtMap).length) {
        lines.push("  target:");
        Object.entries(tgtMap).forEach(([k, v]) => lines.push(`    ${k}: ${v}`));
      }
    }

    lines.push("", "critical_controls:");
    ALL_CONTROLS.filter((c) => state.criticalControls.has(c)).forEach((c) =>
      lines.push(`  - ${c}`)
    );
    return lines.join("\n") + "\n";
  }

  function syncBuilderToYaml() {
    el("cfgYamlEditor").value = buildYamlFromBuilder();
  }

  function populateBuilderFromParsed(parsed) {
    if (!parsed) return;
    const keys = Array.isArray(parsed.keys) ? parsed.keys : parsed.keys ? [parsed.keys] : ["transaction_id"];
    el("cfgKeys").value = keys.join(", ");

    if (typeof parsed.amount_column === "string") {
      el("cfgAmtSrc").value = parsed.amount_column;
      el("cfgAmtTgt").value = parsed.amount_column;
    } else if (parsed.amount_column) {
      el("cfgAmtSrc").value = parsed.amount_column.source || "";
      el("cfgAmtTgt").value = parsed.amount_column.target || "";
    }

    if (typeof parsed.date_column === "string") {
      el("cfgDateSrc").value = parsed.date_column;
      el("cfgDateTgt").value = parsed.date_column;
    } else if (parsed.date_column) {
      el("cfgDateSrc").value = parsed.date_column.source || "";
      el("cfgDateTgt").value = parsed.date_column.target || "";
    } else {
      el("cfgDateSrc").value = "";
      el("cfgDateTgt").value = "";
    }

    el("cfgTolerance").value = parsed.tolerance ?? 0.01;
    el("cfgDecSep").value = parsed.decimal_separator ?? ".";
    el("cfgThouSep").value = parsed.thousands_separator ?? ",";
    el("cfgMaxUnmatched").value = parsed.max_unmatched_pct ?? "";
    el("cfgMaxMismatch").value = parsed.max_mismatch_pct ?? "";
    state.columnMappings = parsed.column_mappings || { source: {}, target: {} };

    if (Array.isArray(parsed.critical_controls)) {
      state.criticalControls = new Set(parsed.critical_controls.map((c) => String(c).toUpperCase()));
    } else {
      state.criticalControls = new Set(DEFAULT_CRITICAL);
    }
    renderCriticalButtons();
  }

  function showError(msg) {
    const box = el("errorAlert");
    if (!msg) {
      box.classList.add("hidden");
      box.textContent = "";
    } else {
      box.classList.remove("hidden");
      box.textContent = msg;
    }
  }

  function renderColumnChips(containerId, cols) {
    const target = el(containerId);
    if (!cols || !cols.length) {
      target.innerHTML = "";
      return;
    }
    target.innerHTML = cols.map((c) => `<span class="col-chip">${escapeHtml(c)}</span>`).join("");
  }

  async function inspectHeaders(side) {
    if (state.staticMode) {
      try {
        let text = "";
        if (state.useSample) {
          const fname = state.sampleVariant === "clean" ? "ledger_clean.csv" : "ledger_sample.csv";
          const tgtName = state.sampleVariant === "clean" ? "bank_clean.csv" : "bank_sample.csv";
          const [sr, tr] = await Promise.all([
            fetch(`static/sample_data/${fname}`),
            fetch(`static/sample_data/${tgtName}`),
          ]);
          if (sr.ok) renderColumnChips("sourceColsPreview", window.ReconBrowser.parseCsv((await sr.text()).split(/\r?\n/)[0]).headers);
          if (tr.ok) renderColumnChips("targetColsPreview", window.ReconBrowser.parseCsv((await tr.text()).split(/\r?\n/)[0]).headers);
        } else {
          const file = side === "source" ? state.sourceFile : state.targetFile;
          if (file && file.name.toLowerCase().endsWith(".csv")) {
            text = await file.slice(0, 16384).text();
            const firstLine = text.split(/\r?\n/)[0] || "";
            const cols = window.ReconBrowser.parseCsv(firstLine).headers;
            renderColumnChips(side === "source" ? "sourceColsPreview" : "targetColsPreview", cols);
          }
        }
      } catch (_) {
        // Ignore static header inspection error
      }
      return;
    }

    const form = new FormData();
    if (state.useSample) {
      form.append("use_sample", "true");
      form.append("sample_variant", state.sampleVariant);
    } else {
      if (side === "source" && state.sourceFile) form.append("source_file", state.sourceFile);
      if (side === "target" && state.targetFile) form.append("target_file", state.targetFile);
    }
    try {
      const resp = await fetch("api/inspect-headers", { method: "POST", body: form });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data.source_columns) renderColumnChips("sourceColsPreview", data.source_columns);
      if (data.target_columns) renderColumnChips("targetColsPreview", data.target_columns);
    } catch (_) {
      // Ignore header inspection failure silently
    }
  }

  function setupDropzone(zoneId, inputId, side) {
    const zone = el(zoneId);
    const input = el(inputId);
    const nameEl = el(side === "source" ? "sourceFileName" : "targetFileName");

    const handleFile = (file) => {
      if (!file) return;
      setSampleMode(false);
      if (side === "source") state.sourceFile = file;
      else state.targetFile = file;
      const sizeKb = (file.size / 1024).toFixed(1);
      nameEl.textContent = `${file.name} (${sizeKb} KB)`;
      inspectHeaders(side);
    };

    zone.addEventListener("click", () => input.click());
    zone.addEventListener("dragover", (e) => {
      e.preventDefault();
      zone.classList.add("dragover");
    });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      if (e.dataTransfer.files.length) handleFile(e.dataTransfer.files[0]);
    });
    input.addEventListener("change", () => {
      if (input.files.length) handleFile(input.files[0]);
    });
  }

  function setSampleMode(enabled, variant = state.sampleVariant) {
    state.useSample = enabled;
    state.sampleVariant = variant;
    el("sampleBanner").classList.toggle("hidden", !enabled);
    el("uploadGroup").classList.toggle("hidden", enabled);
    if (enabled) {
      const isClean = variant === "clean";
      el("sampleBannerTitle").textContent = isClean
        ? "Clean Sample active (Expected: PASS)"
        : "Exception Demo active (10k Faults)";
      el("sampleBannerSub").textContent = isClean
        ? "ledger_clean.csv vs bank_clean.csv"
        : "ledger_sample.csv vs bank_sample.csv";
    }
  }

  async function detectRuntimeMode() {
    try {
      const resp = await fetch("api/health", { cache: "no-store" });
      if (resp.ok) {
        const data = await resp.json();
        if (data && data.status === "ok") {
          state.staticMode = false;
          el("runtimeModeBadge").classList.add("hidden");
          return;
        }
      }
    } catch (_) {
      // Fall back to static browser mode
    }
    state.staticMode = true;
    el("runtimeModeBadge").classList.remove("hidden");
  }

  async function loadSamplePresetAndConfig(autoEnableSample = false, variant = "clean") {
    try {
      if (state.staticMode) {
        const resp = await fetch("static/sample_data/config.example.yaml");
        if (!resp.ok) throw new Error("Missing static sample config");
        const yamlText = await resp.text();
        state.baseYamlTemplate = yamlText;
        el("cfgYamlEditor").value = yamlText;
        populateBuilderFromParsed(window.ReconBrowser.parseYamlConfig(yamlText));
        if (autoEnableSample) setSampleMode(true, variant);
        return;
      }

      const resp = await fetch("api/sample-config");
      const data = await resp.json();
      state.baseYamlTemplate = data.config_yaml || "";
      if (state.baseYamlTemplate) {
        el("cfgYamlEditor").value = state.baseYamlTemplate;
      }
      if (data.config_parsed) {
        populateBuilderFromParsed(data.config_parsed);
      }
      if (autoEnableSample && (variant === "clean" ? data.clean_sample_available : data.sample_available)) {
        setSampleMode(true, variant);
      }
    } catch (err) {
      showError(`Failed to load default configuration: ${err.message}`);
    }
  }

  async function executeReconciliation() {
    showError("");
    if (!state.useSample && (!state.sourceFile || !state.targetFile)) {
      showError("Please select both a Source file and a Target file, or click 'Load 10k Sample'.");
      return;
    }

    const yamlText =
      state.configMode === "builder" ? buildYamlFromBuilder() : el("cfgYamlEditor").value;
    if (state.configMode === "builder") {
      el("cfgYamlEditor").value = yamlText;
    }

    const tolVal = el("cfgTolerance").value.trim();
    const expSha = el("expectedShaInput").value.trim();
    const noMatched = el("noMatchedCheck").checked;

    const btn = el("btnRunRecon");
    btn.disabled = true;
    el("runBtnSpinner").classList.remove("hidden");
    el("runBtnLabel").textContent = "Reconciling...";

    try {
      let data;
      if (state.staticMode) {
        let sourceText = "";
        let targetText = "";
        let sourceName = "";
        let targetName = "";
        if (state.useSample) {
          const isClean = state.sampleVariant === "clean";
          sourceName = isClean ? "ledger_clean.csv" : "ledger_sample.csv";
          targetName = isClean ? "bank_clean.csv" : "bank_sample.csv";
          const [sr, tr] = await Promise.all([
            fetch(`static/sample_data/${sourceName}`),
            fetch(`static/sample_data/${targetName}`),
          ]);
          if (!sr.ok || !tr.ok) throw new Error("Sample CSV assets failed to load.");
          sourceText = await sr.text();
          targetText = await tr.text();
        } else {
          if (
            !state.sourceFile.name.toLowerCase().endsWith(".csv") ||
            !state.targetFile.name.toLowerCase().endsWith(".csv")
          ) {
            throw new Error(
              "GitHub Pages static mode supports .csv files in-browser. For .xlsx files, run the local Python server."
            );
          }
          sourceName = state.sourceFile.name;
          targetName = state.targetFile.name;
          [sourceText, targetText] = await Promise.all([
            state.sourceFile.text(),
            state.targetFile.text(),
          ]);
        }
        data = await window.ReconBrowser.runReconciliationInBrowser({
          sourceText,
          targetText,
          sourceName,
          targetName,
          configYaml: yamlText,
          toleranceOverride: tolVal !== "" ? parseFloat(tolVal) : null,
          expectedSourceSha256: expSha || null,
          includeMatched: !noMatched,
        });
        state.browserHistory.unshift(data);
        if (state.browserHistory.length > 20) state.browserHistory.pop();
      } else {
        const form = new FormData();
        form.append("use_sample", state.useSample ? "true" : "false");
        form.append("sample_variant", state.sampleVariant);
        if (!state.useSample) {
          form.append("source_file", state.sourceFile);
          form.append("target_file", state.targetFile);
        }
        form.append("config_yaml", yamlText);
        if (tolVal !== "") form.append("tolerance", tolVal);
        if (expSha) form.append("expected_source_sha256", expSha);
        form.append("no_matched_sheet", noMatched ? "true" : "false");

        const resp = await fetch("api/reconcile", { method: "POST", body: form });
        data = await resp.json();
        if (!resp.ok) {
          throw new Error(data.detail || `Server returned ${resp.status}`);
        }
      }
      renderRunResults(data);
      refreshHistoryList();
    } catch (err) {
      showError(err.message);
    } finally {
      btn.disabled = false;
      el("runBtnSpinner").classList.add("hidden");
      el("runBtnLabel").textContent = "Execute Reconciliation";
    }
  }

  function renderRunResults(run) {
    state.currentRun = run;
    el("emptyState").classList.add("hidden");
    el("resultsView").classList.remove("hidden");

    // Banner
    const badge = el("overallStatusBadge");
    badge.textContent = run.overall_status;
    badge.className = `status-pill status-${run.overall_status.toLowerCase()}`;
    el("exitCodeBadge").textContent = `EXIT ${run.exit_code}`;
    const csBanner = (run.charts && run.charts.controls_summary) || {};
    if (run.overall_status === "PASS") {
      el("bannerHeading").textContent = "All Controls Passed";
      el("bannerExplanation").textContent =
        "Zero discrepancies detected — datasets reconcile cleanly within tolerance.";
    } else if (run.overall_status === "WARNING") {
      el("bannerHeading").textContent = "Completed with Warnings";
      el("bannerExplanation").textContent =
        "All critical controls passed; advisory or threshold-band warnings were logged.";
    } else {
      el("bannerHeading").textContent = "Reconciliation Completed — Exceptions Flagged";
      el("bannerExplanation").textContent =
        `${csBanner.critical_fail || 1} critical control(s) flagged data discrepancies in the input files (tool executed normally).`;
    }
    el("bannerMeta").textContent =
      `Run ID: ${run.run_id} | ${run.inputs.source_name} vs ${run.inputs.target_name} | ` +
      `${run.elapsed_seconds.toFixed(2)}s | Peak ${run.peak_memory_mb.toFixed(1)} MB`;

    // Downloads
    const excelBtn = el("dlExcelBtn");
    if (run.downloads["reconciliation_report.xlsx"]) {
      excelBtn.href = run.downloads["reconciliation_report.xlsx"];
      excelBtn.classList.remove("hidden");
    } else {
      excelBtn.classList.add("hidden");
    }
    el("dlAuditBtn").href = run.downloads["recon_audit.log"] || "#";
    const csvMenu = el("csvMenuList");
    csvMenu.innerHTML = Object.entries(run.downloads)
      .filter(([name]) => name.endsWith(".csv"))
      .map(([name, url]) => `<a href="${url}" download>${escapeHtml(name)}</a>`)
      .join("");

    // KPIs
    const c = run.counts;
    const src = run.source_summary;
    const tgt = run.target_summary;
    const vb = run.variance_bridge;
    const matchPct = c.matched_total > 0 ? (c.matched_within_tol / c.matched_total) * 100 : 0;

    el("kpiMatched").textContent = fmtInt(c.matched_within_tol);
    el("kpiMatchRate").textContent = `${matchPct.toFixed(2)}% of ${fmtInt(c.matched_total)} matched keys`;
    el("kpiTrueMismatch").textContent = fmtInt(c.true_mismatches);
    el("kpiDupAffected").textContent = `${fmtInt(c.duplicate_affected_mismatches)} duplicate-affected`;
    el("kpiMissingTotal").textContent = fmtInt(c.missing_in_target + c.missing_in_source);
    el("kpiMissingSplit").textContent = `${fmtInt(c.missing_in_target)} target / ${fmtInt(c.missing_in_source)} source`;
    el("kpiDuplicates").textContent = fmtInt(c.duplicate_rows);
    el("kpiDupKeys").textContent = `${fmtInt(src.duplicate_key_count + tgt.duplicate_key_count)} distinct keys`;
    el("kpiDqRows").textContent = fmtInt(c.data_quality_rows);
    el("kpiDqSplit").textContent =
      `${fmtInt(src.null_key_count + tgt.null_key_count)} null / ${fmtInt(src.invalid_amount_count + tgt.invalid_amount_count)} bad amt`;
    el("kpiTotalDiff").textContent = fmtSigned(vb.control_total_diff, 2);
    el("kpiResidual").textContent = `Residual: ${fmtSigned(vb.unexplained_residual, 2)}`;

    // Controls Matrix
    el("controlsTableBody").innerHTML = run.controls
      .map(
        (ctrl) => `
      <tr>
        <td class="mono"><strong>${escapeHtml(ctrl.control_id)}</strong></td>
        <td>${escapeHtml(ctrl.name)}</td>
        <td><span class="pill ${ctrl.critical ? "pill-muted" : "pill-warn"}">${ctrl.critical ? "CRITICAL" : "ADVISORY"}</span></td>
        <td>${statusPill(ctrl.status)}</td>
        <td>${escapeHtml(ctrl.details)}</td>
      </tr>`
      )
      .join("");

    // Variance Bridge
    const bridgeItems = [
      { label: "Control Total Diff (Src - Tgt)", val: vb.control_total_diff, isTotal: true },
      { label: "(+) Missing in Target", val: vb.missing_in_target_amount },
      { label: "(-) Missing in Source", val: -vb.missing_in_source_amount },
      { label: "(+/-) Net True Mismatches", val: vb.net_true_mismatch_diff },
      { label: "(+/-) Duplicate Effect", val: vb.duplicate_effect },
      { label: "(+/-) Within-Tolerance Diffs", val: vb.within_tolerance_diff },
      { label: "(+/-) Invalid/Null Rows", val: vb.invalid_and_null_row_effect },
      { label: "(=) Explained Variance", val: vb.explained_total, isTotal: true },
      { label: "Unexplained Residual", val: vb.unexplained_residual, isTotal: true },
    ];
    const maxAbs = Math.max(
      1,
      ...bridgeItems.slice(1, 7).map((i) => Math.abs(i.val))
    );
    el("residualBadge").textContent = `Residual: ${fmtSigned(vb.unexplained_residual, 2)}`;
    el("residualBadge").className =
      Math.abs(vb.unexplained_residual) < 0.01 ? "pill pill-pass mono" : "pill pill-fail mono";

    el("varianceBridgeBody").innerHTML = bridgeItems
      .map((item) => {
        const pct = item.isTotal ? 100 : Math.min(100, (Math.abs(item.val) / maxAbs) * 100);
        const barCls = Math.abs(item.val) < 1e-6 ? "bar-zero" : item.val >= 0 ? "bar-pos" : "bar-neg";
        return `
        <div class="bridge-row ${item.isTotal ? "bridge-total" : ""}">
          <span>${escapeHtml(item.label)}</span>
          <div class="bridge-bar-track">
            <div class="bridge-bar-fill ${barCls}" style="width:${pct.toFixed(1)}%"></div>
          </div>
          <span class="bridge-amt">${fmtSigned(item.val, 2)}</span>
        </div>`;
      })
      .join("");

    // Count Proof
    const cp = run.count_proof;
    const renderProof = (title, p, missLabel) => `
      <div class="proof-line">
        <div class="proof-title">${title}</div>
        <div class="proof-chain">
          <span class="proof-node">${fmtInt(p.raw)} raw</span>
          <span class="proof-arrow">&rarr;</span>
          <span class="proof-node">-${fmtInt(p.null_keys)} null = ${fmtInt(p.valid_keys)} valid</span>
          <span class="proof-arrow">&rarr;</span>
          <span class="proof-node">-${fmtInt(p.duplicate_excess)} dup = ${fmtInt(p.unique_keys)} unique</span>
          <span class="proof-arrow">==</span>
          <span class="proof-node">${fmtInt(p.matched)} matched + ${fmtInt(p.missing)} ${missLabel}</span>
        </div>
      </div>`;
    el("countProofBody").innerHTML =
      renderProof("Source Count Proof", cp.source, "missing_in_target") +
      renderProof("Target Count Proof", cp.target, "missing_in_source");

    // Stage Timings
    const st = run.stage_timings_seconds || {};
    const stageMeta = [
      ["load", "#2563eb"],
      ["normalize", "#7c3aed"],
      ["reconcile", "#0891b2"],
      ["controls", "#059669"],
      ["report", "#d97706"],
    ];
    const totalT = Math.max(0.001, st.total || 0.001);
    el("telemetryTimingBadge").textContent = `${totalT.toFixed(2)}s | ${run.peak_memory_mb.toFixed(1)} MB`;
    el("stageTimingsBody").innerHTML = `
      <div class="timing-bar">
        ${stageMeta
          .map(([k, color]) => {
            const w = ((st[k] || 0) / totalT) * 100;
            return `<div style="width:${w.toFixed(2)}%;background:${color}" title="${k}: ${(st[k] || 0).toFixed(3)}s"></div>`;
          })
          .join("")}
      </div>
      <div class="timing-legend">
        ${stageMeta
          .map(
            ([k, color]) =>
              `<span><span class="legend-dot" style="background:${color}"></span>${k}: ${(st[k] || 0).toFixed(3)}s</span>`
          )
          .join("")}
      </div>`;

    // Hashes
    el("hashesBody").innerHTML = `
      <div class="hash-row"><span class="muted">Source SHA-256</span><span class="mono">${escapeHtml(run.inputs.source_sha256.slice(0, 24))}...</span></div>
      <div class="hash-row"><span class="muted">Target SHA-256</span><span class="mono">${escapeHtml(run.inputs.target_sha256.slice(0, 24))}...</span></div>
      <div class="hash-row"><span class="muted">Config SHA-256</span><span class="mono">${escapeHtml(run.inputs.config_sha256.slice(0, 24))}...</span></div>`;

    // Exception Tab Counts
    el("badge_amount_mismatches").textContent = fmtInt(c.amount_mismatches_total);
    el("badge_missing_in_target").textContent = fmtInt(c.missing_in_target);
    el("badge_missing_in_source").textContent = fmtInt(c.missing_in_source);
    el("badge_duplicates").textContent = fmtInt(c.duplicate_rows);
    el("badge_data_quality").textContent = fmtInt(c.data_quality_rows);
    el("badge_matched").textContent = fmtInt(c.matched_total);

    renderDashboardCharts(run);
    renderExplorerTable();
  }

  function jumpToExplorerTab(tabName, searchVal = "", rootCause = "ALL") {
    state.activeTab = tabName;
    state.rootCauseFilter = rootCause;
    state.searchText = searchVal;
    state.page = 1;
    el("tableSearchInput").value = searchVal;

    el("exceptionTabs").querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    el("rootCauseFilterGroup").querySelectorAll(".seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.rc === rootCause);
    });

    renderExplorerTable();
    const explorer = el("exceptionTabs").closest(".card");
    if (explorer) explorer.scrollIntoView({ behavior: "auto", block: "start" });
  }

  function renderDashboardCharts(run) {
    const charts = run.charts || {};

    // 1. Outcome Donut Chart (pure SVG)
    const palette = {
      matched: "#059669",
      true_mismatch: "#dc2626",
      dup_affected: "#f59e0b",
      missing_target: "#2563eb",
      missing_source: "#7c3aed",
      unparseable: "#475569",
    };
    const breakdown = charts.outcome_breakdown || [];
    const totalOutcome = breakdown.reduce((acc, item) => acc + (item.count || 0), 0);
    const radius = 50;
    const circumference = 2 * Math.PI * radius;
    let offset = 0;

    const segmentsSvg =
      totalOutcome > 0
        ? breakdown
            .filter((item) => item.count > 0)
            .map((item) => {
              const frac = item.count / totalOutcome;
              const dash = Math.max(2, frac * circumference);
              const seg = `<circle cx="69" cy="69" r="${radius}" fill="transparent"
                stroke="${palette[item.key] || "#64748b"}" stroke-width="18"
                stroke-dasharray="${dash.toFixed(2)} ${(circumference - dash).toFixed(2)}"
                stroke-dashoffset="${(-offset).toFixed(2)}"
                transform="rotate(-90 69 69)">
                <title>${escapeHtml(item.label)}: ${fmtInt(item.count)}</title>
              </circle>`;
              offset += dash;
              return seg;
            })
            .join("")
        : `<circle cx="69" cy="69" r="${radius}" fill="transparent" stroke="#e2e8f0" stroke-width="18" />`;

    const matchedItem = breakdown.find((b) => b.key === "matched");
    const matchShare =
      totalOutcome > 0 && matchedItem ? ((matchedItem.count / totalOutcome) * 100).toFixed(1) : "0.0";

    el("outcomeDonutBox").innerHTML = `
      <svg class="donut-svg" viewBox="0 0 138 138" aria-label="Outcome distribution chart">
        <circle cx="69" cy="69" r="${radius}" fill="transparent" stroke="#f1f5f9" stroke-width="18" />
        ${segmentsSvg}
        <text x="69" y="65" text-anchor="middle" font-size="16" font-weight="800" fill="#0f172a">${matchShare}%</text>
        <text x="69" y="81" text-anchor="middle" font-size="10" font-weight="600" fill="#64748b">MATCHED</text>
      </svg>
      <div class="donut-legend">
        ${breakdown
          .map(
            (item) => `
          <div class="legend-item" data-tab="${escapeHtml(item.tab)}" data-key="${escapeHtml(item.key)}">
            <span class="legend-left">
              <span class="legend-swatch" style="background:${palette[item.key] || "#64748b"}"></span>
              <span class="legend-name">${escapeHtml(item.label)}</span>
            </span>
            <span class="legend-val">${fmtInt(item.count)}</span>
          </div>`
          )
          .join("")}
      </div>`;

    el("outcomeDonutBox").querySelectorAll(".legend-item").forEach((row) => {
      row.addEventListener("click", () => {
        const key = row.dataset.key;
        const rc =
          key === "true_mismatch"
            ? "TRUE_MISMATCH"
            : key === "dup_affected"
              ? "DUPLICATE_AFFECTED"
              : "ALL";
        jumpToExplorerTab(row.dataset.tab, "", rc);
      });
    });

    // 2. Control Health Scorecard
    const cs = charts.controls_summary || { pass: 0, warning: 0, fail: 0, total: 8, pass_rate_pct: 0 };
    const passPill = el("controlPassRatePill");
    passPill.textContent = `${cs.pass}/${cs.total} PASS (${cs.pass_rate_pct}%)`;
    passPill.className =
      cs.critical_fail > 0 ? "pill pill-fail mono" : cs.warning > 0 ? "pill pill-warn mono" : "pill pill-pass mono";

    const passW = (cs.pass / Math.max(1, cs.total)) * 100;
    const warnW = (cs.warning / Math.max(1, cs.total)) * 100;
    const failW = (cs.fail / Math.max(1, cs.total)) * 100;

    el("controlScorecardBox").innerHTML = `
      <div class="score-tiles">
        ${run.controls
          .map(
            (c) => `
          <div class="score-tile tile-${c.status.toLowerCase()}" title="${escapeHtml(c.name)}: ${escapeHtml(c.details)}">
            <div class="score-tile-id">${escapeHtml(c.control_id)}</div>
            <div class="score-tile-status">${escapeHtml(c.status)}</div>
            <div class="score-tile-crit">${c.critical ? "CRIT" : "ADV"}</div>
          </div>`
          )
          .join("")}
      </div>
      <div class="score-summary-bar">
        <div style="width:${passW}%;background:#059669" title="PASS: ${cs.pass}"></div>
        <div style="width:${warnW}%;background:#d97706" title="WARNING: ${cs.warning}"></div>
        <div style="width:${failW}%;background:#dc2626" title="FAIL: ${cs.fail}"></div>
      </div>
      <div class="score-summary-meta">
        <span>PASS: <strong>${cs.pass}</strong></span>
        <span>WARN: <strong>${cs.warning}</strong></span>
        <span>FAIL: <strong>${cs.fail}</strong> (${cs.critical_fail || 0} critical)</span>
      </div>`;

    // 3. Mismatch Magnitude Buckets
    const buckets = charts.mismatch_buckets || [];
    const maxBucketCount = Math.max(1, ...buckets.map((b) => b.count || 0));
    el("mismatchBucketsBox").innerHTML = buckets
      .map((b) => {
        const pct = ((b.count || 0) / maxBucketCount) * 100;
        return `
        <div class="bucket-row">
          <div class="bucket-top">
            <span><strong>${escapeHtml(b.label)}</strong></span>
            <span class="mono small">${fmtInt(b.count)} keys &bull; $${fmtAmt(b.total_abs_diff, 2)}</span>
          </div>
          <div class="bucket-track">
            <div class="bucket-fill" style="width:${pct.toFixed(1)}%"></div>
          </div>
        </div>`;
      })
      .join("");

    // 4. Daily Volume & Exception Activity (SVG bar chart)
    const daily = charts.daily_volume || [];
    if (!daily.length) {
      el("dailyVolumeSpan").textContent = "No date column configured";
      el("dailyVolumeChartBox").innerHTML =
        `<div class="muted small" style="padding:28px 8px;text-align:center;">Configure a <code>date_column</code> to view daily volume and exception trends.</div>`;
    } else {
      el("dailyVolumeSpan").textContent = `${daily[0].date} to ${daily[daily.length - 1].date} (${daily.length} days)`;
      const svgW = 540;
      const svgH = 165;
      const padL = 8;
      const padR = 8;
      const padT = 14;
      const padB = 22;
      const plotW = svgW - padL - padR;
      const plotH = svgH - padT - padB;
      const maxVol = Math.max(1, ...daily.map((d) => d.matched_count));
      const barStep = plotW / daily.length;
      const barW = Math.max(3, Math.min(18, barStep * 0.72));

      const bars = daily
        .map((d, idx) => {
          const h = (d.matched_count / maxVol) * plotH;
          const x = padL + idx * barStep + (barStep - barW) / 2;
          const y = padT + plotH - h;
          const hasErr = d.mismatch_count > 0;
          const fill = hasErr ? "#2563eb" : "#93c5fd";
          const errDot = hasErr
            ? `<circle cx="${(x + barW / 2).toFixed(1)}" cy="${Math.max(6, y - 4).toFixed(1)}" r="2.5" fill="#dc2626" />`
            : "";
          return `<g>
            <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(2, h).toFixed(1)}" rx="2" fill="${fill}">
              <title>${escapeHtml(d.date)}: ${fmtInt(d.matched_count)} matched, ${fmtInt(d.mismatch_count)} exceptions, $${fmtAmt(d.total_amount, 2)}</title>
            </rect>
            ${errDot}
          </g>`;
        })
        .join("");

      const peakDay = daily.reduce((best, cur) => (cur.matched_count > best.matched_count ? cur : best), daily[0]);
      el("dailyVolumeChartBox").innerHTML = `
        <svg class="trend-svg" viewBox="0 0 ${svgW} ${svgH}" preserveAspectRatio="xMidYMid meet">
          <line x1="${padL}" y1="${padT + plotH}" x2="${svgW - padR}" y2="${padT + plotH}" stroke="#e2e8f0" stroke-width="1" />
          ${bars}
          <text x="${padL}" y="${svgH - 5}" font-size="10" fill="#64748b">${escapeHtml(daily[0].date)}</text>
          <text x="${svgW - padR}" y="${svgH - 5}" text-anchor="end" font-size="10" fill="#64748b">${escapeHtml(daily[daily.length - 1].date)}</text>
        </svg>
        <div class="trend-footer">
          <span>Peak day: <strong>${escapeHtml(peakDay.date)}</strong> (${fmtInt(peakDay.matched_count)} txns)</span>
          <span><span class="legend-dot" style="background:#dc2626"></span>Days with mismatches</span>
        </div>`;
    }

    // 5. Top Variance Drivers
    const drivers = charts.top_variances || [];
    if (!drivers.length) {
      el("topVariancesBox").innerHTML =
        `<div class="muted small" style="padding:28px 8px;text-align:center;">No variances detected — all records matched cleanly.</div>`;
    } else {
      const maxImpact = Math.max(1, ...drivers.map((d) => d.abs_impact || 0));
      el("topVariancesBox").innerHTML = drivers
        .map((d) => {
          const pct = ((d.abs_impact || 0) / maxImpact) * 100;
          const barColor =
            d.category === "DUPLICATE_AFFECTED"
              ? "#d97706"
              : d.signed_impact >= 0
                ? "#2563eb"
                : "#dc2626";
          const firstKeyToken = String(d.key_label).split(" | ")[0];
          return `
          <div class="driver-row" data-tab="${escapeHtml(d.tab)}" data-search="${escapeHtml(firstKeyToken)}" data-cat="${escapeHtml(d.category)}">
            <span class="driver-key" title="${escapeHtml(d.key_label)}">${escapeHtml(d.key_label)}</span>
            <span>${statusPill(d.category)}</span>
            <div class="driver-bar-track">
              <div class="driver-bar-fill" style="width:${pct.toFixed(1)}%;background:${barColor}"></div>
            </div>
            <span class="bridge-amt">${fmtSigned(d.signed_impact, 2)}</span>
          </div>`;
        })
        .join("");

      el("topVariancesBox").querySelectorAll(".driver-row").forEach((row) => {
        row.addEventListener("click", () => {
          const cat = row.dataset.cat;
          const rc =
            cat === "TRUE_MISMATCH" || cat === "DUPLICATE_AFFECTED" ? cat : "ALL";
          jumpToExplorerTab(row.dataset.tab, row.dataset.search, rc);
        });
      });
    }
  }

  function renderExplorerTable() {
    if (!state.currentRun) return;
    const tab = state.activeTab;
    const preview = state.currentRun.previews[tab] || { columns: [], rows: [], total_rows: 0 };

    el("rootCauseFilterGroup").classList.toggle("hidden", tab !== "amount_mismatches");

    const csvMap = {
      amount_mismatches: "amount_mismatches.csv",
      missing_in_target: "missing_in_target.csv",
      missing_in_source: "missing_in_source.csv",
      duplicates: "duplicates.csv",
      data_quality: "data_quality.csv",
      matched: "matched.csv",
    };
    const csvName = csvMap[tab];
    const csvUrl = state.currentRun.downloads[csvName];
    const dlBtn = el("tabDownloadCsv");
    dlBtn.classList.toggle("hidden", !csvUrl);
    if (csvUrl) dlBtn.href = csvUrl;

    const noteEl = el("previewTruncateNote");
    if (preview.truncated) {
      noteEl.classList.remove("hidden");
      noteEl.textContent =
        `Showing first ${fmtInt(preview.rows.length)} of ${fmtInt(preview.total_rows)} total rows. ` +
        `Download ${csvName || "the full report"} for complete records.`;
    } else {
      noteEl.classList.add("hidden");
    }

    let rows = preview.rows || [];
    if (tab === "amount_mismatches" && state.rootCauseFilter !== "ALL") {
      rows = rows.filter((r) => r.root_cause === state.rootCauseFilter);
    }
    const q = state.searchText.trim().toLowerCase();
    if (q) {
      rows = rows.filter((r) =>
        Object.values(r).some((v) => v !== null && String(v).toLowerCase().includes(q))
      );
    }

    const cols = preview.columns || [];
    const pager = el("explorerPagination");
    if (!cols.length) {
      el("explorerHead").innerHTML = "";
      el("explorerBody").innerHTML =
        `<tr><td class="muted" style="padding:20px;">No records or preview omitted.</td></tr>`;
      pager.innerHTML = "";
      return;
    }

    const numericHints = ["amount", "diff", "row_number", "dup_count", "occurrence_count"];
    const isNumCol = (c) => numericHints.some((h) => c.toLowerCase().includes(h));
    const statusCols = new Set(["status", "match_status", "root_cause", "issue_type"]);

    el("explorerHead").innerHTML =
      "<tr>" +
      cols.map((c) => `<th class="${isNumCol(c) ? "num" : ""}">${escapeHtml(c)}</th>`).join("") +
      "</tr>";

    if (!rows.length) {
      el("explorerBody").innerHTML =
        `<tr><td colspan="${cols.length}" class="muted" style="padding:20px;text-align:center;">No matching rows in preview.</td></tr>`;
      pager.innerHTML = `<span>0 rows</span>`;
      return;
    }

    const totalFiltered = rows.length;
    const totalPages = Math.max(1, Math.ceil(totalFiltered / state.pageSize));
    if (state.page > totalPages) state.page = totalPages;
    const startIdx = (state.page - 1) * state.pageSize;
    const pageRows = rows.slice(startIdx, startIdx + state.pageSize);

    el("explorerBody").innerHTML = pageRows
      .map((row) => {
        const tds = cols.map((c) => {
          const val = row[c];
          if (val === null || val === undefined) return `<td class="muted">—</td>`;
          if (statusCols.has(c)) return `<td>${statusPill(val)}</td>`;
          if (isNumCol(c) && typeof val === "number") {
            const isCount = c.includes("row_number") || c.includes("count");
            return `<td class="num">${isCount ? fmtInt(val) : fmtAmt(val, 2)}</td>`;
          }
          return `<td>${escapeHtml(val)}</td>`;
        });
        return `<tr>${tds.join("")}</tr>`;
      })
      .join("");

    pager.innerHTML = `
      <span>Showing ${fmtInt(startIdx + 1)}–${fmtInt(startIdx + pageRows.length)} of ${fmtInt(totalFiltered)} preview rows</span>
      <div class="pagination-btns">
        <button id="btnPrevPage" class="btn btn-secondary btn-sm" type="button" ${state.page <= 1 ? "disabled" : ""}>Prev</button>
        <span class="mono">Page ${state.page} / ${totalPages}</span>
        <button id="btnNextPage" class="btn btn-secondary btn-sm" type="button" ${state.page >= totalPages ? "disabled" : ""}>Next</button>
      </div>`;
    el("btnPrevPage").addEventListener("click", () => {
      if (state.page > 1) { state.page -= 1; renderExplorerTable(); }
    });
    el("btnNextPage").addEventListener("click", () => {
      if (state.page < totalPages) { state.page += 1; renderExplorerTable(); }
    });
  }

  async function refreshHistoryList() {
    try {
      let runs = [];
      if (state.staticMode) {
        runs = state.browserHistory.map((r) => ({
          run_id: r.run_id,
          overall_status: r.overall_status,
          source_name: r.inputs.source_name,
          target_name: r.inputs.target_name,
          elapsed_seconds: r.elapsed_seconds,
          source_rows: r.source_summary.raw_row_count,
          target_rows: r.target_summary.raw_row_count,
        }));
      } else {
        const resp = await fetch("api/runs");
        if (!resp.ok) return;
        runs = await resp.json();
      }
      el("historyCount").textContent = runs.length;
      el("historyList").innerHTML = runs.length
        ? runs
            .map(
              (r) => `
          <div class="history-item" data-run-id="${escapeHtml(r.run_id)}">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              ${statusPill(r.overall_status)}
              <span class="mono small muted">${Number(r.elapsed_seconds).toFixed(2)}s</span>
            </div>
            <div style="font-weight:600;margin-top:6px;">${escapeHtml(r.source_name)} vs ${escapeHtml(r.target_name)}</div>
            <div class="small muted mono">${fmtInt(r.source_rows)} / ${fmtInt(r.target_rows)} rows • ${escapeHtml(r.run_id.slice(0, 8))}</div>
          </div>`
            )
            .join("")
        : `<div class="muted small" style="padding:12px;">No runs recorded yet.</div>`;

      el("historyList").querySelectorAll(".history-item").forEach((card) => {
        card.addEventListener("click", async () => {
          if (state.staticMode) {
            const found = state.browserHistory.find((item) => item.run_id === card.dataset.runId);
            if (found) {
              renderRunResults(found);
              el("historyDrawer").classList.add("hidden");
            }
            return;
          }
          const respRun = await fetch(`api/runs/${card.dataset.runId}`);
          if (respRun.ok) {
            renderRunResults(await respRun.json());
            el("historyDrawer").classList.add("hidden");
          }
        });
      });
    } catch (_) {
      // Ignore history fetch errors
    }
  }

  async function init() {
    renderCriticalButtons();
    setupDropzone("sourceDropzone", "sourceFileInput", "source");
    setupDropzone("targetDropzone", "targetFileInput", "target");

    el("modeBuilderBtn").addEventListener("click", () => {
      state.configMode = "builder";
      el("modeBuilderBtn").classList.add("active");
      el("modeYamlBtn").classList.remove("active");
      el("builderPane").classList.remove("hidden");
      el("yamlPane").classList.add("hidden");
    });

    el("modeYamlBtn").addEventListener("click", () => {
      syncBuilderToYaml();
      state.configMode = "yaml";
      el("modeYamlBtn").classList.add("active");
      el("modeBuilderBtn").classList.remove("active");
      el("yamlPane").classList.remove("hidden");
      el("builderPane").classList.add("hidden");
    });

    el("btnUseSample").addEventListener("click", () => {
      setSampleMode(true, "exceptions");
      inspectHeaders("source");
    });
    el("btnClearSample").addEventListener("click", () => setSampleMode(false));

    const runPreset = async (variant) => {
      await loadSamplePresetAndConfig(true, variant);
      setSampleMode(true, variant);
      await executeReconciliation();
    };
    el("btnTopClean").addEventListener("click", () => runPreset("clean"));
    el("btnHeroClean").addEventListener("click", () => runPreset("clean"));
    el("btnTopSample").addEventListener("click", () => runPreset("exceptions"));
    el("btnHeroSample").addEventListener("click", () => runPreset("exceptions"));
    el("btnRunRecon").addEventListener("click", executeReconciliation);

    el("exceptionTabs").querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        el("exceptionTabs").querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.activeTab = btn.dataset.tab;
        state.page = 1;
        renderExplorerTable();
      });
    });

    el("rootCauseFilterGroup").querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        el("rootCauseFilterGroup").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.rootCauseFilter = btn.dataset.rc;
        state.page = 1;
        renderExplorerTable();
      });
    });

    let searchTimer = null;
    el("tableSearchInput").addEventListener("input", (e) => {
      clearTimeout(searchTimer);
      const val = e.target.value;
      searchTimer = setTimeout(() => {
        state.searchText = val;
        state.page = 1;
        renderExplorerTable();
      }, 120);
    });

    el("btnCsvMenu").addEventListener("click", (e) => {
      e.stopPropagation();
      el("csvMenuList").classList.toggle("hidden");
    });
    document.addEventListener("click", () => el("csvMenuList").classList.add("hidden"));

    el("btnHistory").addEventListener("click", () => {
      refreshHistoryList();
      el("historyDrawer").classList.remove("hidden");
    });
    el("btnCloseDrawer").addEventListener("click", () => el("historyDrawer").classList.add("hidden"));
    el("drawerBackdrop").addEventListener("click", () => el("historyDrawer").classList.add("hidden"));

    await detectRuntimeMode();
    await loadSamplePresetAndConfig(false, "clean");
    refreshHistoryList();
  }

  document.addEventListener("DOMContentLoaded", () => { init(); });
})();
