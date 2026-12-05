/* Client-side reconciliation engine for static GitHub Pages deployments. */
(() => {
  "use strict";

  const DEFAULT_CRITICAL = ["C2", "C3", "C4", "C6", "C7", "C8"];
  const CURRENCY_RE = /[\$€£¥₹\s]/g;
  const FLOAT_INT_KEY_RE = /^([+-]?\d+)\.0+$/;
  const FORMULA_PREFIX_RE = /^[=+\-@\t\r]/;

  function parseYamlConfig(yamlText) {
    const lines = String(yamlText || "").split(/\r?\n/);
    const root = {};
    const stack = [{ indent: -1, obj: root, key: null, parentObj: null }];

    for (const rawLine of lines) {
      const commentStripped = rawLine.replace(/(?:^|\s)#.*$/, "");
      if (!commentStripped.trim()) continue;
      const indent = commentStripped.search(/\S/);
      const trimmed = commentStripped.trim();

      while (stack.length > 1 && indent <= stack[stack.length - 1].indent) {
        stack.pop();
      }
      const parent = stack[stack.length - 1];

      if (trimmed.startsWith("- ")) {
        const val = unquote(trimmed.slice(2).trim());
        if (!Array.isArray(parent.obj)) {
          const arr = [];
          if (parent.parentObj && parent.key) {
            parent.parentObj[parent.key] = arr;
          }
          parent.obj = arr;
        }
        parent.obj.push(val);
        continue;
      }

      const colonIdx = trimmed.indexOf(":");
      if (colonIdx === -1) continue;
      const k = trimmed.slice(0, colonIdx).trim();
      const rest = trimmed.slice(colonIdx + 1).trim();

      const targetObj = Array.isArray(parent.obj) ? root : parent.obj;
      if (rest === "") {
        const child = {};
        targetObj[k] = child;
        stack.push({ indent, obj: child, key: k, parentObj: targetObj });
      } else if (rest.startsWith("[") && rest.endsWith("]")) {
        const inner = rest.slice(1, -1).trim();
        targetObj[k] = inner ? inner.split(",").map((s) => unquote(s.trim())).filter(Boolean) : [];
      } else {
        targetObj[k] = parseScalar(rest);
      }
    }

    const keys = Array.isArray(root.keys)
      ? root.keys.map(String)
      : root.keys
        ? [String(root.keys)]
        : ["transaction_id"];

    const parseSide = (val, fallback) => {
      if (!val) return { source: fallback, target: fallback };
      if (typeof val === "string") return { source: val, target: val };
      return { source: val.source || fallback, target: val.target || fallback };
    };

    const amt = parseSide(root.amount_column, "amount");
    const dt = root.date_column ? parseSide(root.date_column, null) : { source: null, target: null };
    const mappings = root.column_mappings || {};
    const srcMap = mappings.source || {};
    const tgtMap = mappings.target || (!mappings.source && !mappings.target ? mappings : {});

    const crit = Array.isArray(root.critical_controls)
      ? new Set(root.critical_controls.map((c) => String(c).toUpperCase()))
      : new Set(DEFAULT_CRITICAL);

    return {
      keys,
      amount_column: amt,
      date_column: dt,
      canonical_amount_source: srcMap[amt.source] || amt.source,
      canonical_amount_target: tgtMap[amt.target] || amt.target,
      canonical_date_source: dt.source ? srcMap[dt.source] || dt.source : null,
      canonical_date_target: dt.target ? tgtMap[dt.target] || dt.target : null,
      tolerance: root.tolerance !== undefined ? Number(root.tolerance) : 0.01,
      case_mode: String(root.case_mode || "upper").toLowerCase(),
      decimal_separator: String(root.decimal_separator || "."),
      thousands_separator: String(root.thousands_separator || ","),
      max_unmatched_pct: root.max_unmatched_pct !== undefined && root.max_unmatched_pct !== null ? Number(root.max_unmatched_pct) : null,
      max_mismatch_pct: root.max_mismatch_pct !== undefined && root.max_mismatch_pct !== null ? Number(root.max_mismatch_pct) : null,
      column_mappings: { source: srcMap, target: tgtMap },
      critical_controls: crit,
    };
  }

  function unquote(s) {
    if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
      return s.slice(1, -1);
    }
    return s;
  }

  function parseScalar(raw) {
    const s = unquote(raw);
    if (s === "null" || s === "~") return null;
    if (s === "true") return true;
    if (s === "false") return false;
    if (/^-?\d+(\.\d+)?$/.test(s)) return Number(s);
    return s;
  }

  function parseCsv(text) {
    const rows = [];
    let currentRow = [];
    let field = "";
    let inQuotes = false;

    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (inQuotes) {
        if (ch === '"') {
          if (text[i + 1] === '"') {
            field += '"';
            i++;
          } else {
            inQuotes = false;
          }
        } else {
          field += ch;
        }
      } else if (ch === '"') {
        inQuotes = true;
      } else if (ch === ",") {
        currentRow.push(field);
        field = "";
      } else if (ch === "\r" || ch === "\n") {
        if (ch === "\r" && text[i + 1] === "\n") i++;
        currentRow.push(field);
        field = "";
        if (currentRow.length > 1 || currentRow[0] !== "") {
          rows.push(currentRow);
        }
        currentRow = [];
      } else {
        field += ch;
      }
    }
    if (field !== "" || currentRow.length > 0) {
      currentRow.push(field);
      if (currentRow.length > 1 || currentRow[0] !== "") {
        rows.push(currentRow);
      }
    }

    if (!rows.length) return { headers: [], records: [] };
    const headers = rows[0].map((h) => String(h).trim());
    const records = [];
    for (let r = 1; r < rows.length; r++) {
      const obj = { row_number: r + 1 };
      const vals = rows[r];
      for (let c = 0; c < headers.length; c++) {
        obj[headers[c]] = vals[c] !== undefined ? vals[c] : "";
      }
      records.push(obj);
    }
    return { headers, records };
  }

  async function sha256Hex(text) {
    const enc = new TextEncoder().encode(text);
    const buf = await crypto.subtle.digest("SHA-256", enc);
    return Array.from(new Uint8Array(buf))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }

  function applyRename(records, headers, renameMap) {
    const mappedHeaders = headers.map((h) => renameMap[h] || h);
    if (!Object.keys(renameMap).length) return { headers: mappedHeaders, records };
    const renamed = records.map((rec) => {
      const out = { row_number: rec.row_number };
      for (const h of headers) {
        out[renameMap[h] || h] = rec[h];
      }
      return out;
    });
    return { headers: mappedHeaders, records: renamed };
  }

  function normalizeKeyStr(raw, caseMode) {
    if (raw === null || raw === undefined) return null;
    let s = String(raw).trim();
    if (!s) return null;
    const low = s.toLowerCase();
    if (low === "nan" || low === "none" || low === "null") return null;
    s = s.replace(FLOAT_INT_KEY_RE, "$1");
    if (caseMode === "upper") s = s.toUpperCase();
    else if (caseMode === "lower") s = s.toLowerCase();
    return s;
  }

  function normalizeDateStr(raw) {
    if (raw === null || raw === undefined) return null;
    const s = String(raw).trim();
    if (!s) return null;
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
    const parsed = new Date(s);
    if (Number.isNaN(parsed.getTime())) return null;
    return parsed.toISOString().slice(0, 10);
  }

  function parseAmount(raw, decimalSep, thousandsSep) {
    if (raw === null || raw === undefined) return null;
    const s = String(raw).trim();
    if (!s) return null;
    const low = s.toLowerCase();
    if (low === "nan" || low === "none" || low === "null") return null;

    const isDr = /(?:^DR\b|\bDR$)/i.test(s);
    const isCr = /(?:^CR\b|\bCR$)/i.test(s);
    let cleaned = s.replace(/^\s*(?:CR|DR)\s*|\s*(?:CR|DR)\s*$/gi, "");
    cleaned = cleaned.replace(CURRENCY_RE, "");
    if (thousandsSep) {
      cleaned = cleaned.split(thousandsSep).join("");
    }
    if (decimalSep && decimalSep !== ".") {
      cleaned = cleaned.replace(decimalSep, ".");
    }
    cleaned = cleaned.replace(/^\((.+)\)$/, "-$1");
    cleaned = cleaned.replace(/^(.+)-$/, "-$1");
    if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(cleaned)) return null;
    let num = Number(cleaned);
    if (!Number.isFinite(num)) return null;
    if (isDr && !isCr && num > 0) num = -num;
    return num;
  }

  function normalizeDataset(records, cfg, side) {
    const isSrc = side === "SOURCE";
    const amtCol = isSrc ? cfg.canonical_amount_source : cfg.canonical_amount_target;
    const dateCol = isSrc ? cfg.canonical_date_source : cfg.canonical_date_target;

    const validKeyRows = [];
    const dataQualityRows = [];
    let nullKeyCount = 0;
    let invalidAmountCount = 0;
    let validAmountSum = 0;
    let nullKeyValidAmountSum = 0;

    for (const raw of records) {
      const row = { ...raw };
      if (dateCol) {
        row[dateCol] = normalizeDateStr(row[dateCol]);
      }

      let hasNullKey = false;
      for (const k of cfg.keys) {
        if (dateCol && k === dateCol) {
          if (!row[k]) hasNullKey = true;
        } else {
          row[k] = normalizeKeyStr(row[k], cfg.case_mode);
          if (row[k] === null) hasNullKey = true;
        }
      }

      const numAmt = parseAmount(raw[amtCol], cfg.decimal_separator, cfg.thousands_separator);
      const hasInvalidAmt = numAmt === null;
      row[amtCol] = numAmt;
      row._has_invalid_amt = hasInvalidAmt;

      if (hasNullKey) nullKeyCount++;
      if (hasInvalidAmt) invalidAmountCount++;
      if (!hasInvalidAmt) {
        validAmountSum += numAmt;
        if (hasNullKey) nullKeyValidAmountSum += numAmt;
      }

      if (hasNullKey || hasInvalidAmt) {
        const issueType =
          hasNullKey && hasInvalidAmt
            ? "NULL_KEY; INVALID_AMOUNT"
            : hasNullKey
              ? "NULL_KEY"
              : "INVALID_AMOUNT";
        const dqRow = { dataset: side, row_number: raw.row_number, issue_type: issueType };
        for (const [col, val] of Object.entries(raw)) {
          if (col !== "row_number") dqRow[col] = val;
        }
        dataQualityRows.push(dqRow);
      }

      if (!hasNullKey) {
        validKeyRows.push(row);
      }
    }

    return {
      rawRowCount: records.length,
      validKeyRows,
      dataQualityRows,
      nullKeyCount,
      invalidAmountCount,
      validAmountSum,
      nullKeyValidAmountSum,
      amtCol,
      dateCol,
    };
  }

  function detectDuplicates(validRows, keys, amtCol, sideLabel) {
    const groups = new Map();
    for (const row of validRows) {
      const keyStr = keys.map((k) => row[k]).join("\u0001");
      let arr = groups.get(keyStr);
      if (!arr) {
        arr = [];
        groups.set(keyStr, arr);
      }
      arr.push(row);
    }

    const dupReport = [];
    const dedupMap = new Map();
    let dupRowCount = 0;
    let dupKeyCount = 0;

    for (const [keyStr, rows] of groups.entries()) {
      if (rows.length > 1) {
        dupKeyCount++;
        dupRowCount += rows.length;
        let sumAmt = 0;
        let validAmtCount = 0;
        let anyInvalid = false;
        for (const r of rows) {
          const rep = { dataset: sideLabel, row_number: r.row_number };
          for (const [c, v] of Object.entries(r)) {
            if (c !== "row_number" && c !== "_has_invalid_amt") rep[c] = v;
          }
          rep.occurrence_count = rows.length;
          dupReport.push(rep);

          if (r[amtCol] !== null && !r._has_invalid_amt) {
            sumAmt += r[amtCol];
            validAmtCount++;
          } else {
            anyInvalid = true;
          }
        }
        const agg = { ...rows[0] };
        agg[amtCol] = validAmtCount > 0 ? sumAmt : null;
        agg._dup_count = rows.length;
        agg._has_invalid_amt = anyInvalid;
        dedupMap.set(keyStr, agg);
      } else {
        const single = { ...rows[0] };
        single._dup_count = 1;
        dedupMap.set(keyStr, single);
      }
    }

    return { dupReport, dedupMap, dupRowCount, dupKeyCount };
  }

  function round10(n) {
    return Math.round(n * 1e10) / 1e10;
  }

  function toCsvString(columns, rows) {
    const esc = (v) => {
      if (v === null || v === undefined) return "";
      let s = String(v);
      if (typeof v === "string" && FORMULA_PREFIX_RE.test(s)) s = `'${s}`;
      if (/[",\r\n]/.test(s)) return `"${s.replaceAll('"', '""')}"`;
      return s;
    };
    const headerLine = columns.map(esc).join(",");
    const dataLines = rows.map((r) => columns.map((c) => esc(r[c])).join(","));
    return [headerLine, ...dataLines].join("\r\n");
  }

  function makeDownloadUrl(content, mime) {
    return URL.createObjectURL(new Blob([content], { type: mime }));
  }

  async function runReconciliationInBrowser({
    sourceText,
    targetText,
    sourceName,
    targetName,
    configYaml,
    toleranceOverride = null,
    expectedSourceSha256 = null,
    includeMatched = false,
  }) {
    const runId = crypto.randomUUID ? crypto.randomUUID() : `browser-${Date.now()}`;
    const tTotalStart = performance.now();

    const cfg = parseYamlConfig(configYaml);
    if (toleranceOverride !== null && Number.isFinite(toleranceOverride)) {
      cfg.tolerance = toleranceOverride;
    }

    const tLoad0 = performance.now();
    const [sourceHash, targetHash, configHash] = await Promise.all([
      sha256Hex(sourceText),
      sha256Hex(targetText),
      sha256Hex(configYaml),
    ]);
    const rawSrcParsed = parseCsv(sourceText);
    const rawTgtParsed = parseCsv(targetText);
    const srcRenamed = applyRename(rawSrcParsed.records, rawSrcParsed.headers, cfg.column_mappings.source);
    const tgtRenamed = applyRename(rawTgtParsed.records, rawTgtParsed.headers, cfg.column_mappings.target);

    for (const col of [...cfg.keys, cfg.canonical_amount_source, ...(cfg.canonical_date_source ? [cfg.canonical_date_source] : [])]) {
      if (!srcRenamed.headers.includes(col)) {
        throw new Error(`Source file '${sourceName}' is missing required column '${col}'.`);
      }
    }
    for (const col of [...cfg.keys, cfg.canonical_amount_target, ...(cfg.canonical_date_target ? [cfg.canonical_date_target] : [])]) {
      if (!tgtRenamed.headers.includes(col)) {
        throw new Error(`Target file '${targetName}' is missing required column '${col}'.`);
      }
    }
    const tLoad = (performance.now() - tLoad0) / 1000;

    const tNorm0 = performance.now();
    const normSrc = normalizeDataset(srcRenamed.records, cfg, "SOURCE");
    const normTgt = normalizeDataset(tgtRenamed.records, cfg, "TARGET");
    const tNorm = (performance.now() - tNorm0) / 1000;

    const tRec0 = performance.now();
    const srcDup = detectDuplicates(normSrc.validKeyRows, cfg.keys, normSrc.amtCol, "SOURCE");
    const tgtDup = detectDuplicates(normTgt.validKeyRows, cfg.keys, normTgt.amtCol, "TARGET");

    const srcMergeAmt = `${normSrc.amtCol}_source`;
    const tgtMergeAmt = `${normTgt.amtCol}_target`;

    const missingInTarget = [];
    const missingInSource = [];
    const matched = [];
    const amountMismatches = [];

    let missingInTargetAmt = 0;
    let missingInSourceAmt = 0;
    let netTrueMismatchDiff = 0;
    let duplicateEffect = 0;
    let withinToleranceDiff = 0;
    let unparseableMatchedEffect = 0;
    let trueMismatchCount = 0;
    let dupAffectedCount = 0;
    let unparseableMatchCount = 0;
    let matchedWithinTol = 0;

    const allKeys = new Set([...srcDup.dedupMap.keys(), ...tgtDup.dedupMap.keys()]);
    for (const keyStr of allKeys) {
      const sRow = srcDup.dedupMap.get(keyStr);
      const tRow = tgtDup.dedupMap.get(keyStr);

      if (sRow && !tRow) {
        const out = {};
        for (const k of cfg.keys) out[k] = sRow[k];
        for (const [c, v] of Object.entries(sRow)) {
          if (!cfg.keys.includes(c) && !["row_number", "_dup_count", "_has_invalid_amt"].includes(c)) {
            out[`${c}_source`] = v;
          }
        }
        out.source_row_number = sRow.row_number;
        out.source_dup_count = sRow._dup_count;
        out.status = "MISSING_IN_TARGET";
        if (sRow[normSrc.amtCol] !== null) missingInTargetAmt += sRow[normSrc.amtCol];
        missingInTarget.push(out);
      } else if (!sRow && tRow) {
        const out = {};
        for (const k of cfg.keys) out[k] = tRow[k];
        for (const [c, v] of Object.entries(tRow)) {
          if (!cfg.keys.includes(c) && !["row_number", "_dup_count", "_has_invalid_amt"].includes(c)) {
            out[`${c}_target`] = v;
          }
        }
        out.target_row_number = tRow.row_number;
        out.target_dup_count = tRow._dup_count;
        out.status = "MISSING_IN_SOURCE";
        if (tRow[normTgt.amtCol] !== null) missingInSourceAmt += tRow[normTgt.amtCol];
        missingInSource.push(out);
      } else if (sRow && tRow) {
        const out = {};
        for (const k of cfg.keys) out[k] = sRow[k];
        for (const [c, v] of Object.entries(sRow)) {
          if (!cfg.keys.includes(c) && !["row_number", "_dup_count", "_has_invalid_amt"].includes(c)) {
            out[`${c}_source`] = v;
          }
        }
        out.source_row_number = sRow.row_number;
        out.source_dup_count = sRow._dup_count;
        for (const [c, v] of Object.entries(tRow)) {
          if (!cfg.keys.includes(c) && !["row_number", "_dup_count", "_has_invalid_amt"].includes(c)) {
            out[`${c}_target`] = v;
          }
        }
        out.target_row_number = tRow.row_number;
        out.target_dup_count = tRow._dup_count;

        const sVal = sRow[normSrc.amtCol];
        const tVal = tRow[normTgt.amtCol];
        const invalidPair = sVal === null || tVal === null || sRow._has_invalid_amt || tRow._has_invalid_amt;
        const diff = sVal !== null && tVal !== null ? sVal - tVal : null;
        const absDiff = diff !== null ? Math.abs(diff) : null;
        const outsideTol = !invalidPair && round10(absDiff) > round10(cfg.tolerance);
        const dupAffected = sRow._dup_count > 1 || tRow._dup_count > 1;

        out.amount_diff = diff !== null ? round10(diff) : null;
        out.abs_amount_diff = absDiff !== null ? round10(absDiff) : null;
        out.match_status = invalidPair ? "AMOUNT_UNPARSEABLE" : outsideTol ? "AMOUNT_MISMATCH" : "MATCHED";
        out.root_cause = invalidPair
          ? "UNPARSEABLE_AMOUNT"
          : outsideTol
            ? dupAffected
              ? "DUPLICATE_AFFECTED"
              : "TRUE_MISMATCH"
            : "WITHIN_TOLERANCE";

        const signedNanDiff = (sVal || 0) - (tVal || 0);
        if (invalidPair) {
          unparseableMatchCount++;
          unparseableMatchedEffect += signedNanDiff;
        } else if (outsideTol) {
          if (dupAffected) {
            dupAffectedCount++;
            duplicateEffect += signedNanDiff;
          } else {
            trueMismatchCount++;
            netTrueMismatchDiff += signedNanDiff;
          }
          amountMismatches.push(out);
        } else {
          matchedWithinTol++;
          if (dupAffected) duplicateEffect += signedNanDiff;
          else withinToleranceDiff += signedNanDiff;
        }
        matched.push(out);
      }
    }

    const duplicates = [...srcDup.dupReport, ...tgtDup.dupReport];
    const dataQuality = [...normSrc.dataQualityRows, ...normTgt.dataQualityRows];

    const controlTotalDiff = normSrc.validAmountSum - normTgt.validAmountSum;
    const invalidAndNullEffect =
      unparseableMatchedEffect + (normSrc.nullKeyValidAmountSum - normTgt.nullKeyValidAmountSum);
    const explainedTotal =
      missingInTargetAmt -
      missingInSourceAmt +
      netTrueMismatchDiff +
      duplicateEffect +
      withinToleranceDiff +
      invalidAndNullEffect;
    let unexplainedResidual = controlTotalDiff - explainedTotal;
    if (Math.abs(unexplainedResidual) < 1e-6) unexplainedResidual = 0;
    const tRec = (performance.now() - tRec0) / 1000;

    // Controls C1-C8
    const tCtrl0 = performance.now();
    const crit = cfg.critical_controls;
    const totalUnmatched = missingInTarget.length + missingInSource.length;
    const totalUniqueKeys = matched.length + totalUnmatched;
    const unmatchedPct = totalUnmatched > 0 ? (totalUnmatched / Math.max(1, totalUniqueKeys)) * 100 : 0;
    const validMatchedCnt = matched.length - unparseableMatchCount;
    const mismatchPct = trueMismatchCount > 0 ? (trueMismatchCount / Math.max(1, validMatchedCnt)) * 100 : 0;

    const c1Diff = normSrc.rawRowCount - normTgt.rawRowCount;
    const c2Diff = Math.abs(controlTotalDiff);
    const c2Pass = round10(c2Diff) <= round10(cfg.tolerance);
    const totalNull = normSrc.nullKeyCount + normTgt.nullKeyCount;
    const totalBadAmt = normSrc.invalidAmountCount + normTgt.invalidAmountCount;
    const totalDupRows = srcDup.dupRowCount + tgtDup.dupRowCount;

    let c8Status = "PASS";
    let c8Details = `source_sha256=${sourceHash.slice(0, 16)}..., target_sha256=${targetHash.slice(0, 16)}...`;
    if (normSrc.rawRowCount === 0 || normTgt.rawRowCount === 0) {
      c8Status = "FAIL";
      c8Details = "Empty input dataset detected (0 rows).";
    } else if (sourceHash === targetHash) {
      c8Status = "FAIL";
      c8Details = `Source and target files have identical SHA-256 hashes (${sourceHash.slice(0, 16)}...); refusing self-comparison.`;
    } else if (expectedSourceSha256 && sourceHash.toLowerCase() !== expectedSourceSha256.trim().toLowerCase()) {
      c8Status = "FAIL";
      c8Details = `Source SHA-256 mismatch vs expected ${expectedSourceSha256.slice(0, 16)}...`;
    }

    const controls = [
      {
        control_id: "C1",
        name: "Record Count Comparison",
        status: c1Diff === 0 ? (normSrc.rawRowCount === 0 ? "WARNING" : "PASS") : "FAIL",
        critical: crit.has("C1"),
        details: c1Diff === 0
          ? `Record counts match: source=${normSrc.rawRowCount.toLocaleString()}, target=${normTgt.rawRowCount.toLocaleString()}.`
          : `Record count mismatch: source=${normSrc.rawRowCount.toLocaleString()}, target=${normTgt.rawRowCount.toLocaleString()} (diff=${c1Diff >= 0 ? "+" : ""}${c1Diff}).`,
        metrics: { source_count: normSrc.rawRowCount, target_count: normTgt.rawRowCount, difference: c1Diff },
      },
      {
        control_id: "C2",
        name: "Control Total Comparison",
        status: c2Pass ? "PASS" : "FAIL",
        critical: crit.has("C2"),
        details: `Source total=${normSrc.validAmountSum.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}, Target total=${normTgt.validAmountSum.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}, abs_diff=${c2Diff.toFixed(4)} (${c2Pass ? "within" : "exceeds"} tolerance=${cfg.tolerance.toFixed(4)}).`,
        metrics: { source_total: normSrc.validAmountSum, target_total: normTgt.validAmountSum, abs_difference: c2Diff },
      },
      {
        control_id: "C3",
        name: "Null/Blank Key Check",
        status: totalNull === 0 ? "PASS" : "FAIL",
        critical: crit.has("C3"),
        details: totalNull === 0 ? "No null or blank keys detected." : `Detected ${totalNull} rows with null/blank keys (source=${normSrc.nullKeyCount}, target=${normTgt.nullKeyCount}).`,
        metrics: { total_null_keys: totalNull },
      },
      {
        control_id: "C4",
        name: "Invalid/Non-Numeric Amount Check",
        status: totalBadAmt === 0 ? "PASS" : "FAIL",
        critical: crit.has("C4"),
        details: totalBadAmt === 0 ? "All amount values parsed cleanly." : `Detected ${totalBadAmt} rows with invalid/non-numeric amounts (source=${normSrc.invalidAmountCount}, target=${normTgt.invalidAmountCount}).`,
        metrics: { total_invalid_amounts: totalBadAmt },
      },
      {
        control_id: "C5",
        name: "Duplicate Key Check",
        status: totalDupRows === 0 ? "PASS" : "FAIL",
        critical: crit.has("C5"),
        details: totalDupRows === 0 ? "No duplicate keys detected." : `Detected ${totalDupRows} duplicate rows across ${srcDup.dupKeyCount + tgtDup.dupKeyCount} keys (source_rows=${srcDup.dupRowCount}, target_rows=${tgtDup.dupRowCount}).`,
        metrics: { total_duplicate_rows: totalDupRows },
      },
      {
        control_id: "C6",
        name: "Unmatched Record Check",
        status: totalUnmatched === 0 ? "PASS" : cfg.max_unmatched_pct !== null && unmatchedPct <= cfg.max_unmatched_pct ? "WARNING" : "FAIL",
        critical: crit.has("C6"),
        details: totalUnmatched === 0 ? "All valid keys matched between source and target." : `Detected ${totalUnmatched} unmatched keys (missing_in_target=${missingInTarget.length}, missing_in_source=${missingInSource.length}).`,
        metrics: { total_unmatched: totalUnmatched, unmatched_pct: unmatchedPct },
      },
      {
        control_id: "C7",
        name: "Amount Mismatch Check",
        status: trueMismatchCount === 0 ? "PASS" : cfg.max_mismatch_pct !== null && mismatchPct <= cfg.max_mismatch_pct ? "WARNING" : "FAIL",
        critical: crit.has("C7"),
        details: trueMismatchCount === 0
          ? `All non-duplicate matched keys are within tolerance (${cfg.tolerance.toFixed(4)}).`
          : `Detected ${trueMismatchCount} TRUE_MISMATCH keys exceeding tolerance (${cfg.tolerance.toFixed(4)})${dupAffectedCount ? ` (excluding ${dupAffectedCount} DUPLICATE_AFFECTED)` : ""}.`,
        metrics: { true_amount_mismatches: trueMismatchCount, duplicate_affected_mismatches: dupAffectedCount },
      },
      {
        control_id: "C8",
        name: "File Integrity (SHA-256)",
        status: c8Status,
        critical: crit.has("C8"),
        details: c8Details,
        metrics: { source_sha256: sourceHash, target_sha256: targetHash },
      },
    ];
    const tCtrl = (performance.now() - tCtrl0) / 1000;

    const hasCritFail = controls.some((c) => c.critical && c.status === "FAIL");
    const hasWarnOrAdv = controls.some((c) => c.status === "FAIL" || c.status === "WARNING");
    const overallStatus = hasCritFail ? "FAIL" : hasWarnOrAdv ? "WARNING" : "PASS";
    const exitCode = overallStatus === "FAIL" ? 1 : 0;

    // Charts
    const bucketsSpec = [
      ["$0.01 – $10", 0, 10],
      ["$10 – $100", 10, 100],
      ["$100 – $1,000", 100, 1000],
      ["> $1,000", 1000, Infinity],
    ];
    const mismatchBuckets = bucketsSpec.map(([label, lo, hi]) => {
      let count = 0;
      let totalAbs = 0;
      for (const r of amountMismatches) {
        const a = r.abs_amount_diff || 0;
        if (a > lo && a <= hi) {
          count++;
          totalAbs += a;
        }
      }
      return { label, count, total_abs_diff: Math.round(totalAbs * 100) / 100 };
    });

    const topCandidates = [];
    for (const r of [...amountMismatches].sort((a, b) => (b.abs_amount_diff || 0) - (a.abs_amount_diff || 0)).slice(0, 8)) {
      topCandidates.push({
        key_label: cfg.keys.map((k) => r[k]).join(" | "),
        category: r.root_cause,
        signed_impact: Math.round((r.amount_diff || 0) * 100) / 100,
        abs_impact: Math.round((r.abs_amount_diff || 0) * 100) / 100,
        tab: "amount_mismatches",
      });
    }
    for (const r of [...missingInTarget].sort((a, b) => Math.abs(b[srcMergeAmt] || 0) - Math.abs(a[srcMergeAmt] || 0)).slice(0, 6)) {
      const amt = r[srcMergeAmt] || 0;
      topCandidates.push({
        key_label: cfg.keys.map((k) => r[k]).join(" | "),
        category: "MISSING_IN_TARGET",
        signed_impact: Math.round(amt * 100) / 100,
        abs_impact: Math.round(Math.abs(amt) * 100) / 100,
        tab: "missing_in_target",
      });
    }
    for (const r of [...missingInSource].sort((a, b) => Math.abs(b[tgtMergeAmt] || 0) - Math.abs(a[tgtMergeAmt] || 0)).slice(0, 6)) {
      const amt = r[tgtMergeAmt] || 0;
      topCandidates.push({
        key_label: cfg.keys.map((k) => r[k]).join(" | "),
        category: "MISSING_IN_SOURCE",
        signed_impact: Math.round(-amt * 100) / 100,
        abs_impact: Math.round(Math.abs(amt) * 100) / 100,
        tab: "missing_in_source",
      });
    }
    topCandidates.sort((a, b) => b.abs_impact - a.abs_impact);

    const dailyMap = new Map();
    const dateField = normSrc.dateCol ? (cfg.keys.includes(normSrc.dateCol) ? normSrc.dateCol : `${normSrc.dateCol}_source`) : null;
    if (dateField) {
      for (const r of matched) {
        const dt = r[dateField];
        if (!dt) continue;
        let entry = dailyMap.get(dt);
        if (!entry) {
          entry = { date: dt, matched_count: 0, mismatch_count: 0, total_amount: 0 };
          dailyMap.set(dt, entry);
        }
        entry.matched_count++;
        if (r.match_status !== "MATCHED") entry.mismatch_count++;
        entry.total_amount += r[srcMergeAmt] || 0;
      }
    }
    const dailyVolume = [...dailyMap.values()]
      .sort((a, b) => a.date.localeCompare(b.date))
      .slice(-45)
      .map((d) => ({ ...d, total_amount: Math.round(d.total_amount * 100) / 100 }));

    const passCnt = controls.filter((c) => c.status === "PASS").length;
    const warnCnt = controls.filter((c) => c.status === "WARNING").length;
    const failCnt = controls.filter((c) => c.status === "FAIL").length;
    const critFailCnt = controls.filter((c) => c.critical && c.status === "FAIL").length;

    const preview = (rows, fallbackCols, limit = 250) => {
      const cols = rows.length ? Object.keys(rows[0]) : fallbackCols;
      return {
        columns: cols,
        rows: rows.slice(0, limit),
        total_rows: rows.length,
        truncated: rows.length > limit,
      };
    };

    const tRep0 = performance.now();
    const downloads = {
      "controls.csv": makeDownloadUrl(
        toCsvString(["control_id", "name", "status", "critical", "details"], controls),
        "text/csv"
      ),
      "amount_mismatches.csv": makeDownloadUrl(
        toCsvString(amountMismatches.length ? Object.keys(amountMismatches[0]) : cfg.keys, amountMismatches),
        "text/csv"
      ),
      "missing_in_target.csv": makeDownloadUrl(
        toCsvString(missingInTarget.length ? Object.keys(missingInTarget[0]) : cfg.keys, missingInTarget),
        "text/csv"
      ),
      "missing_in_source.csv": makeDownloadUrl(
        toCsvString(missingInSource.length ? Object.keys(missingInSource[0]) : cfg.keys, missingInSource),
        "text/csv"
      ),
      "duplicates.csv": makeDownloadUrl(
        toCsvString(duplicates.length ? Object.keys(duplicates[0]) : ["dataset", "row_number", ...cfg.keys], duplicates),
        "text/csv"
      ),
      "data_quality.csv": makeDownloadUrl(
        toCsvString(dataQuality.length ? Object.keys(dataQuality[0]) : ["dataset", "row_number", "issue_type"], dataQuality),
        "text/csv"
      ),
    };
    if (includeMatched) {
      downloads["matched.csv"] = makeDownloadUrl(
        toCsvString(matched.length ? Object.keys(matched[0]) : cfg.keys, matched),
        "text/csv"
      );
    }

    const totalSec = (performance.now() - tTotalStart) / 1000;
    const tRep = (performance.now() - tRep0) / 1000;

    const auditPayload = {
      run_id: runId,
      mode: "browser_static",
      timestamp_utc: new Date().toISOString(),
      overall_status: overallStatus,
      elapsed_seconds: Number(totalSec.toFixed(4)),
      inputs: { source_name: sourceName, source_sha256: sourceHash, target_name: targetName, target_sha256: targetHash },
      config_sha256: configHash,
      controls,
    };
    downloads["recon_audit.log"] = makeDownloadUrl(
      `${new Date().toISOString()} | INFO | recon_checker.browser | AUDIT_RECORD ${JSON.stringify(auditPayload)}\n`,
      "text/plain"
    );

    const perfMem = performance.memory && performance.memory.usedJSHeapSize
      ? Math.round((performance.memory.usedJSHeapSize / (1024 * 1024)) * 100) / 100
      : 0;

    return {
      run_id: runId,
      browser_mode: true,
      overall_status: overallStatus,
      exit_code: exitCode,
      versions: { recon_checker: "1.0.0", pandas: "Browser JS Engine" },
      elapsed_seconds: totalSec,
      stage_timings_seconds: {
        load: tLoad,
        normalize: tNorm,
        reconcile: tRec,
        controls: tCtrl,
        report: tRep,
        total: totalSec,
      },
      peak_memory_mb: perfMem,
      inputs: {
        source_name: sourceName,
        source_sha256: sourceHash,
        target_name: targetName,
        target_sha256: targetHash,
        config_sha256: configHash,
      },
      counts: {
        matched_within_tol: matchedWithinTol,
        matched_total: matched.length,
        amount_mismatches_total: amountMismatches.length,
        true_mismatches: trueMismatchCount,
        duplicate_affected_mismatches: dupAffectedCount,
        unparseable_matched: unparseableMatchCount,
        missing_in_target: missingInTarget.length,
        missing_in_source: missingInSource.length,
        duplicate_rows: duplicates.length,
        data_quality_rows: dataQuality.length,
      },
      source_summary: {
        raw_row_count: normSrc.rawRowCount,
        valid_key_row_count: normSrc.validKeyRows.length,
        unique_key_count: srcDup.dedupMap.size,
        null_key_count: normSrc.nullKeyCount,
        invalid_amount_count: normSrc.invalidAmountCount,
        duplicate_row_count: srcDup.dupRowCount,
        duplicate_key_count: srcDup.dupKeyCount,
        duplicate_excess_rows: srcDup.dupRowCount - srcDup.dupKeyCount,
        total_amount: normSrc.validAmountSum,
      },
      target_summary: {
        raw_row_count: normTgt.rawRowCount,
        valid_key_row_count: normTgt.validKeyRows.length,
        unique_key_count: tgtDup.dedupMap.size,
        null_key_count: normTgt.nullKeyCount,
        invalid_amount_count: normTgt.invalidAmountCount,
        duplicate_row_count: tgtDup.dupRowCount,
        duplicate_key_count: tgtDup.dupKeyCount,
        duplicate_excess_rows: tgtDup.dupRowCount - tgtDup.dupKeyCount,
        total_amount: normTgt.validAmountSum,
      },
      count_proof: {
        source: {
          raw: normSrc.rawRowCount,
          null_keys: normSrc.nullKeyCount,
          valid_keys: normSrc.validKeyRows.length,
          duplicate_excess: srcDup.dupRowCount - srcDup.dupKeyCount,
          unique_keys: srcDup.dedupMap.size,
          matched: matched.length,
          missing: missingInTarget.length,
        },
        target: {
          raw: normTgt.rawRowCount,
          null_keys: normTgt.nullKeyCount,
          valid_keys: normTgt.validKeyRows.length,
          duplicate_excess: tgtDup.dupRowCount - tgtDup.dupKeyCount,
          unique_keys: tgtDup.dedupMap.size,
          matched: matched.length,
          missing: missingInSource.length,
        },
      },
      variance_bridge: {
        control_total_diff: controlTotalDiff,
        missing_in_target_amount: missingInTargetAmt,
        missing_in_source_amount: missingInSourceAmt,
        net_true_mismatch_diff: netTrueMismatchDiff,
        duplicate_effect: duplicateEffect,
        within_tolerance_diff: withinToleranceDiff,
        invalid_and_null_row_effect: invalidAndNullEffect,
        explained_total: explainedTotal,
        unexplained_residual: unexplainedResidual,
      },
      charts: {
        outcome_breakdown: [
          { key: "matched", label: "Matched (Within Tol)", count: matchedWithinTol, tab: "matched" },
          { key: "true_mismatch", label: "TRUE_MISMATCH", count: trueMismatchCount, tab: "amount_mismatches" },
          { key: "dup_affected", label: "DUPLICATE_AFFECTED", count: dupAffectedCount, tab: "amount_mismatches" },
          { key: "missing_target", label: "Missing in Target", count: missingInTarget.length, tab: "missing_in_target" },
          { key: "missing_source", label: "Missing in Source", count: missingInSource.length, tab: "missing_in_source" },
          { key: "unparseable", label: "Unparseable Matched", count: unparseableMatchCount, tab: "data_quality" },
        ],
        controls_summary: {
          total: controls.length,
          pass: passCnt,
          warning: warnCnt,
          fail: failCnt,
          critical_fail: critFailCnt,
          pass_rate_pct: Math.round((passCnt / controls.length) * 1000) / 10,
        },
        mismatch_buckets: mismatchBuckets,
        top_variances: topCandidates.slice(0, 8),
        daily_volume: dailyVolume,
      },
      controls,
      previews: {
        amount_mismatches: preview(amountMismatches, cfg.keys),
        missing_in_target: preview(missingInTarget, cfg.keys),
        missing_in_source: preview(missingInSource, cfg.keys),
        duplicates: preview(duplicates, ["dataset", "row_number", ...cfg.keys]),
        data_quality: preview(dataQuality, ["dataset", "row_number", "issue_type", ...cfg.keys]),
        matched: preview(matched, cfg.keys, 100),
      },
      include_matched: includeMatched,
      downloads,
    };
  }

  window.ReconBrowser = {
    parseYamlConfig,
    parseCsv,
    runReconciliationInBrowser,
  };
})();
