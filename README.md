# sqlalchemy-cf-analytics-engine

Query [Cloudflare Workers Analytics Engine](https://developers.cloudflare.com/analytics/analytics-engine/)  
datasets as tables with SQLAlchemy 2.x. The package includes a read-only  
SQLAlchemy dialect and Python DBAPI driver for Cloudflare's SQL API. It also
registers the SQLGlot dialect under the name `cfwae`.

## Installation

Use Python 3.11 or newer. From the root of a cloned repository, install the
package into your Python environment.

```bash
python -m pip install .
```

## Connect and list your datasets

You'll need your Cloudflare account ID and an API token with **Account
Analytics: Read** access to that account. For tools that accept a SQLAlchemy
connection string, use the following URI, including the trailing `@`.
The driver connects directly to Cloudflare's API.

```text
cfwae://{account_id}:{api_token}@
```

In Python, set the environment variables `CFWAE_ACCOUNT_ID` and
`CFWAE_API_TOKEN` in your shell, then run this example to print the name
of each available dataset.

```python
import os

from sqlalchemy import URL, create_engine, inspect

url = URL.create(
    "cfwae",
    username=os.environ["CFWAE_ACCOUNT_ID"],
    password=os.environ["CFWAE_API_TOKEN"],
)
engine = create_engine(url)
for dataset in inspect(engine).get_table_names():
    print(dataset)
```

For help creating a token or populating a sample dataset, see the
[Cloudflare setup guide](dev/cloudflare/README.md).

## Query sampled data

Each stored row represents `_sample_interval` events. To estimate the event
count, sum that column. Reuse the engine from above and replace `api_requests`
with a dataset name from your account.

```python
from sqlalchemy import text

with engine.connect() as connection:
    result = connection.execute(text("SELECT SUM(_sample_interval) FROM api_requests"))
    print(result.scalar_one())
```

| Metric | SQL expression |
| --- | --- |
| Stored rows | `count()` |
| Estimated number of events | `SUM(_sample_interval)` |
| Sum of `double1` | `SUM(_sample_interval * double1)` |
| Average of `double1` | `SUM(_sample_interval * double1) / SUM(_sample_interval)` |

## Development

From the repository root, install an editable copy with the development tools.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

Run the same lint, formatting, and test checks as CI. The tests use recorded
API responses and run without Cloudflare credentials.

```bash
ruff check .
ruff format --check .
pytest
```

To apply available lint fixes, run `ruff check --fix .`. To format the code,
run `ruff format .`. See [Contributing](CONTRIBUTING.md) for the pull request
workflow.

## License

Apache License 2.0. See [LICENSE](LICENSE).
