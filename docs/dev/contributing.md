# Contributing to the App

The project is packaged with a light [development environment](dev_environment.md) based on `docker-compose` to help with the local development of the project and to run tests.

- Python linting and formatting: `ruff` and `bandit`.
- YAML linting is done with `yamllint`.
- Django unit tests to ensure the app is working properly.

Documentation is built using [mkdocs](https://www.mkdocs.org/). The [Docker based development environment](dev_environment.md#docker-development-environment) automatically starts a container hosting a live version of the documentation website on [http://localhost:8001](http://localhost:8001) that auto-refreshes when you make any changes to your local files.

## Branching Policy

This project follows [GitHub flow](https://docs.github.com/en/get-started/using-github/github-flow): `main` is the only long-lived branch. Work happens on short-lived branches off `main` and merges back via PR once CI passes.

Nautobot Ssot Unifi observes semantic versioning, as of 1.0.

## Release Policy

To cut a release:

- Bump the version in `pyproject.toml` and merge that change to `main`.
- Push a tag in the form `v<major>.<minor>.<patch>`.
- The [publish workflow](https://github.com/abates/nautobot-app-ssot-unifi/blob/main/.github/workflows/publish.yml) builds the package, creates the GitHub Release with auto-generated notes, and publishes to PyPI.
