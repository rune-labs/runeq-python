.DEFAULT_GOAL := help

##@ Local Development Setup

.PHONY: init
init: ## Initialize the project on a local machine (installs dev dependencies). !important
	uv sync --locked

.PHONY: clean
clean: ## Remove build, test, coverage and docs artifacts.
	rm -rf build/ dist/ *.egg-info/
	rm -rf .coverage coverage.xml test-reports/ htmlcov/
	make -C docs clean

##@ Run tests.

.PHONY: test
test: ## Run unit tests. !important
	uv run python -m unittest -v -k tests

.PHONY: test-single
test-single: ## Run a single test by name. `make test-single TEST_NAME=test_to_run` !important
	uv run python -m unittest -k $(TEST_NAME)

.PHONY: test-coverage
test-coverage: ## Run unit tests with a coverage report.
	uv run coverage run --source runeq -m xmlrunner discover -v -s tests -p '*.py' -o test-reports
	uv run coverage report
	uv run coverage html
	uv run coverage xml

##@ Run linters and formatters.

.PHONY: lint
lint: ## Check formatting, run lint checks and pyright. !important
	uv run ruff format --check .
	uv run ruff check .
	uv run pyright

.PHONY: pyright
pyright: ## Run pyright type checks. !important
	uv run pyright

.PHONY: format
format: ## Format code, sort imports and apply safe lint fixes. !important
	uv run ruff format .
	uv run ruff check --fix .

##@ Docs and packaging.

.PHONY: build-docs
build-docs: ## Build the docs as HTML.
	uv run make -C docs html

.PHONY: build-dist
build-dist: ## Build the sdist and wheel for PyPI.
	uv build
	@echo "====================================="
	@echo "To push to PyPI, run:"
	@echo "   uv publish"
	@echo "====================================="

##@ Help commands.

.PHONY: help
help: ## Show this message. !important
	@echo "Usage: make <target>"
	@echo "Targets:"
	@awk 'BEGIN {FS = ":.*?## "} /^##@ / {section=$$0} /^[a-zA-Z_-]+:.*?## .*!important/ {if (section) {print "\n" substr(section, 5); section=""} desc=$$2; sub(/ ?!important/, "", desc); printf "   %-20s %s\n", $$1, desc}' $(MAKEFILE_LIST)

.PHONY: help-all
help-all: ## Show an exhaustive list of all targets. !important
	@echo "Usage: make <target>"
	@echo "Targets:"
	@awk 'BEGIN {FS = ":.*?## "} /^##@ / {print "\n" substr($$0, 5) } /^[a-zA-Z_-]+:.*?## / {printf "   %-20s %s\n", $$1, $$2}' $(MAKEFILE_LIST)
