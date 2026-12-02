# Release checklist (webapp)

1. All issues in the milestone closed or moved.
2. `pytest -q` green on main.
3. Tag the release on main: `vYYYY.MM.N`.
4. Deploy to staging, run the smoke tests, check the billing sandbox.
5. Deploy to production during the Tuesday or Thursday window.
6. Post the changelog in #releases.
