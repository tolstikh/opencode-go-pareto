# OpenCode Go Pareto

A static dashboard for comparing model intelligence with the number of Artificial Analysis benchmark tasks an OpenCode Go allowance can cover. The chart and catalog support Go, Go Plus, and Go Teams.

## Build locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run:

```sh
uv run --locked generate.py
```

Open `dist/index.html` in a browser. The generated file contains its data, styles, and scripts and can be opened directly from disk. The build uses Python 3.12 or later and has no third-party Python dependencies.

To use a different snapshot or output path:

```sh
uv run --locked generate.py --data data/snapshot.json --output dist/index.html
```

## Publish on GitHub Pages

Push the repository to GitHub on the `main` branch. Under **Settings → Pages → Build and deployment**, select **GitHub Actions** as the source. Run **Deploy dashboard to GitHub Pages** from the **Actions** tab for the first deployment if the initial push ran before Pages was enabled. Subsequent pushes to `main` rebuild and deploy the dashboard.

## Update the data

The checked-in snapshot is dated December 4, 2026 and uses Artificial Analysis Intelligence Index v5.0.2. Builds read the local JSON and do not contact either provider.

- Update `models` from the [OpenCode Go catalog API](https://opencode.ai/inference/go/v1/models). Keep the catalog ID, name, type, and monthly USD allowances. Use `null` for an unmetered entry.
- Update `benchmarks` from [Artificial Analysis](https://artificialanalysis.ai/models?cost=intelligence-vs-cost-per-task). Match on model revision and reasoning effort, then enter the published score and USD cost per task for each comparable configuration. Keep full precision and use the same Intelligence Index version throughout.
- Set `as_of` and `index_version`, then rebuild. Models without a matched benchmark still appear in the catalog.

The generator recomputes estimated tasks/month and Pareto membership for each plan. It uses benchmark workload and published cost figures, so actual task volume can vary with Go pricing, caching, and usage windows.
