# OpenCode Go Pareto

A static dashboard for comparing model intelligence with the number of Artificial Analysis benchmark tasks an OpenCode Go allowance can cover. The chart and catalog support Go, Go Plus, and Go Teams, plus filters for training-data use and zero data retention. Filtering models recalculates the Pareto frontier from the remaining models.

Missing data or found a bad match? [File a bug report](https://github.com/tolstikh/opencode-go-pareto/issues/new) with the model ID and what looks wrong.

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

Set `OPENCODE_API_KEY` and `ARTIFICIAL_ANALYSIS_API_KEY` in your environment, then run these commands from the repo.

```sh
uv run --locked update_snapshot.py
uv run --locked generate.py
```

The updater uses the [OpenCode Go catalog API](https://opencode.ai/docs/console/api/models) and the [Artificial Analysis v2 language model API](https://artificialanalysis.ai/data-api/docs/reference), including cost per Intelligence Index task from the free endpoint. It replaces `data/snapshot.json` only after downloading and validating both catalogs. Use `--dry-run` to check the result without writing. Use `--output PATH` to save a separate snapshot.

The API reports the Index major and minor version and may round scores and costs more than the original website snapshot. Refreshed frontiers can shift with that precision. Snapshot model entries keep the catalog’s `training` and `zdr` booleans so the dashboard can filter on them. Builds read only the local snapshot. GitHub Pages builds can run without API keys.

The updater matches models using provider aliases, canonical and display names, release proximity, and published pricing. It removes access-tier words such as "Free" and "Contributor" from model names, tolerates small availability-date differences, and chooses the closest Artificial Analysis release group. Automatic matching skips ambiguous candidates and configurations with unresolved reasoning effort. Review the unmatched models it prints.

`data/model-matches.json` records reviewed exceptions keyed by Go model ID. Each exception lists the Go canonical ID and the Artificial Analysis slugs, release dates, and reasoning efforts. List every configuration you want to keep for that endpoint. Valid reviewed entries replace automatic matches for that endpoint. Automatic matching runs when no reviewed entry remains valid. Changes to the Go catalog’s release and update dates leave reviewed entries valid. Unmatched models still appear in the catalog.

The generator recomputes estimated tasks/month and Pareto membership for each plan. The highest-scoring unmetered model ranks above finite allowances on the task axis and appears beyond the logarithmic scale. The estimates use benchmark workload and published cost figures, so actual task volume can vary with Go pricing, caching, and usage windows.
