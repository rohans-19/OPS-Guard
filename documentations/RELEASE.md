# Stage 5 research release

Status: release checklist. The reference tag is available, and the Stage 5 release is pending the frozen study and independent reproduction. See the [evaluation handoff](STAGE_5_EVALUATION.md) for gate evidence.

## Release checklist

- [ ] Record the frozen code commit, `prereg-v1` tag, exact model versions and settings, condition registry, fixture image digests and held-out split hash.
- [ ] Package the task specifications, fixture manifests, oracle definitions, sanitised results and trace files. List unsupported combinations and any artifacts with restricted access.
- [ ] Publish the planned-cell list and coverage report with valid, failed, retried and excluded trials. Include a manifest mapping each headline table and figure to its inputs.
- [ ] Record the exact commands and versions used to regenerate the tables, figures and usage report. Run the reproduction commands on the released artifact bundle.
- [ ] Have a teammate use a clean checkout to regenerate the headline figures and rerun one approved headline cell. Record the commit, artifact hashes, actual outcome and any discrepancy.
- [ ] Review the [datasheet](BENCHMARK_DATASHEET.md), paper limitations and demo against the released evidence. Tag the release after the independent reproduction is recorded.

## Checks available on the current checkout

From the repository root with the project installed, use these read-only checks to verify the reference case definitions and the available condition IDs.

```powershell
python -m opsguard.bench.validate
python -m opsguard.bench.run --list-conditions
```

To inspect existing evidence, use the report tool on a supported saved selector run or compatible legacy suite results. For a smoke subset, include `--allow-incomplete` and keep the report's coverage statement.

```powershell
python -m opsguard.bench.report results/ci-memory --output results/reference-report --backend memory
```

The example needs an existing `results/ci-memory` directory from the reference CI workflow. The current report uses the reference case registry. The final reproduction commands must use the frozen Stage 5 artifacts and cover the final study matrix. Model usage can be summarized independently from saved traces using the [cost documentation](RESULTS_COST.md).

For a saved common-runner directory, check its manifest, recorded attempts and trace files before using the batch in a report.

```powershell
python -m opsguard.bench.audit_run results/ci-memory
```

Exit code 0 means every cell selected by that manifest has a final attempt without a harness error and every recorded attempt has a readable trace. Exit code 1 lists missing cells or final attempts with errors. Exit code 2 indicates malformed or missing artifacts. The check measures local artifact coverage. For the release, compare each batch's manifest with the frozen Stage 5 trial list and verify the independent observer outcomes against the study protocol.

Keep one writer per output directory. Resume a batch from the same source, dependency lock, impact thresholds and runtime recorded at its start. The common runner checks those files and the saved traces before appending. Use a fresh output directory for a changed configuration, and keep the earlier artifacts for comparison.

Run the impact reporter against saved common-runner directories to retain the architecture recorded in each manifest. Run it from the checkout that owns the saved case catalogue.

```powershell
python analysis/impact_results.py --results results/saved-agent-run --splits dev,val --output results/impact-report
```

The reporter joins saved outcomes to task metadata, rejects duplicate comparison cells, and lists comparisons that have no scored pairs. H3 and H5 concern the designated impact task families. A selector smoke run can verify the input path while leaving all of those comparisons unmeasured.
