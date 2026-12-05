# Controls Matrix (`C1`–`C8`)

This document specifies the automated audit controls executed by `recon_checker` and how each control contributes to the overall run outcome and exit code (`0` = pass/warning, `1` = critical control failure, `2` = config/input/data error).

| Control ID | Name | Default Criticality | Condition for `PASS` | Condition for `WARNING` | Condition for `FAIL` | Evidence & Metrics Logged |
|---|---|---|---|---|---|---|
| **C1** | Record Count Comparison | Non-critical (Advisory) | `source_raw == target_raw` (> 0) | Both datasets empty (0 rows) | `source_raw != target_raw` | `source_count`, `target_count`, `difference` |
| **C2** | Control Total Comparison | **Critical** | `round(|source_total - target_total|, 10) <= tolerance` | — | `round(|source_total - target_total|, 10) > tolerance` | `source_total`, `target_total`, `difference`, `abs_difference`, `tolerance` |
| **C3** | Null/Blank Key Check | **Critical** | `source_null_keys + target_null_keys == 0` | — | Any row has null/blank key component | `source_null_keys`, `target_null_keys`, `total_null_keys`; rows exported to `Data_Quality` |
| **C4** | Invalid/Non-Numeric Amount Check | **Critical** | `source_invalid_amounts + target_invalid_amounts == 0` | — | Any row fails numeric amount parsing | `source_invalid_amounts`, `target_invalid_amounts`, `total_invalid_amounts`; rows exported to `Data_Quality` |
| **C5** | Duplicate Key Check | Non-critical (Advisory) | `source_duplicate_rows + target_duplicate_rows == 0` | — | Any key appears >1 time in source or target | `source_duplicate_rows`, `target_duplicate_rows`, `source_duplicate_keys`, `target_duplicate_keys`; all copies exported to `Duplicates` |
| **C6** | Unmatched Record Check | **Critical** | `missing_in_target + missing_in_source == 0` | `max_unmatched_pct` set and `0 < unmatched_pct <= max_unmatched_pct` | `unmatched > 0` (when no warning band) or `unmatched_pct > max_unmatched_pct` | `missing_in_target`, `missing_in_source`, `total_unmatched`, `unmatched_pct` |
| **C7** | Amount Mismatch Check | **Critical** | `true_mismatch_count == 0` (ignores `DUPLICATE_AFFECTED` and `AMOUNT_UNPARSEABLE`) | `max_mismatch_pct` set and `0 < mismatch_pct <= max_mismatch_pct` | `true_mismatch_count > 0` (when no warning band) or `mismatch_pct > max_mismatch_pct` | `true_amount_mismatches`, `duplicate_affected_mismatches`, `mismatch_pct`, `tolerance` |
| **C8** | File Integrity (SHA-256) | **Critical** | Both files readable, non-empty (>0 bytes & >0 rows), distinct hashes, and matches `--expected-source-sha256` (if given) | In-memory run without file paths | Missing/unreadable file, 0-byte or 0-row file, `source_sha256 == target_sha256`, or mismatch vs `--expected-source-sha256` | `source_sha256`, `target_sha256`, `expected_source_sha256` |

## Overall Status & Exit Code Rules

- **Overall `FAIL` (exit code `1`)**: One or more critical controls returned `FAIL`.
- **Overall `WARNING` (exit code `0`)**: Zero critical controls returned `FAIL`, and at least one control returned `WARNING` or a non-critical control (`C1`, `C5`) returned `FAIL`.
- **Overall `PASS` (exit code `0`)**: All controls returned `PASS`.
- **Error (exit code `2`)**: Missing/malformed config, missing input file, unsupported extension, or missing required columns.
