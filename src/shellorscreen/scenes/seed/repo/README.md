# webapp

The Acme customer portal: sign-in, projects, the usage dashboard and billing.

## Running locally

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
flask --app app run --debug
```

The app reads its settings from environment variables; see `app/__init__.py`.

## Layout

- `app/auth.py` - sessions, sign-in, password reset, two-factor
- `app/api.py` - the JSON API under `/api/v1`
- `app/billing.py` - plans, invoices, proration
- `app/static`, `app/templates` - the front end
- `tests/` - pytest suite (`pytest -q`)

Bugs and feature requests go in this repository's issue tracker. Label every
issue with one `severity:` and one `component:` label.
