.PHONY: setup validate dag align test lint fmt ci-check check conformance quality ontology-design profile-check oxigraph-test oxigraph-eval oxigraph-cq splink-test splink-fetch splink-eval entity-resolution-eval entity-resolution-cross-vocab rdf-export-eval vehicle-reference-eval vehicle-reference-gold-eval vehicle-reference-postgres-benchmark vehicle-reference-enrichment-benchmark vehicle-reference-http-benchmark vehicle-reference-diff vehicle-reference-check vehicle-reference-refresh vehicle-reference-update vehicle-reference-schedule vehicle-reference-status vehicle-reference-specs faa-reference global-equipment-ingest global-equipment-documents global-equipment-diff global-equipment-entity-review postgres-test query-adapter-eval worldmonitor-crawl openwaters-vessel-crawl openwaters-vessel-ingest osm-import osm-dedup osm-rdf-export osm-oxigraph-load geoserver-up geoserver-down geoserver-status project-events project-events-follow project-events-rebuild project-events-verify clean docs-setup docs-sync docs-serve docs-build console-frontend-check

PY := .venv/bin/python
DATABASE_URL ?= postgresql:///ontology_research

setup:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements.txt

validate:
	$(PY) tools/validate.py \
		--shapes shapes/core_shapes.ttl \
		--shapes shapes/domain_shapes.ttl \
		--shapes shapes/vehicle_reference_shapes.ttl \
		--data benchmarks/datasets/scarborough_2024/incident.ttl
	$(PY) tools/validate.py \
		--shapes shapes/core_shapes.ttl \
		--shapes shapes/domain_shapes.ttl \
		--shapes shapes/vehicle_reference_shapes.ttl \
		--data benchmarks/datasets/quang_nam_2023/rescue.ttl
	$(PY) tools/validate.py \
		--shapes shapes/core_shapes.ttl \
		--shapes shapes/domain_shapes.ttl \
		--shapes shapes/assertion_shapes.ttl \
		--shapes shapes/vehicle_reference_shapes.ttl \
		--data benchmarks/datasets/truong_sa/water_delivery.ttl
	$(PY) tools/validate.py \
		--shapes shapes/core_shapes.ttl \
		--data benchmarks/datasets/sample_data.ttl \
		--data benchmarks/datasets/domain_tracking.ttl \
		--data benchmarks/datasets/multisensor_fusion.ttl
	$(PY) tools/validate.py \
		--shapes shapes/domain_shapes.ttl \
		--data benchmarks/datasets/sample_data.ttl \
		--data benchmarks/datasets/domain_tracking.ttl \
		--data benchmarks/datasets/multisensor_fusion.ttl
	$(PY) tools/validate.py \
		--shapes shapes/identity_shapes.ttl \
		--data benchmarks/datasets/sample_data.ttl \
		--data benchmarks/datasets/domain_tracking.ttl
	$(PY) tools/validate.py \
		--shapes shapes/assertion_shapes.ttl \
		--data benchmarks/datasets/sample_data.ttl \
		--data benchmarks/datasets/domain_tracking.ttl
	$(PY) tools/validate.py \
		--shapes shapes/osm_shapes.ttl \
		--data benchmarks/datasets/osm_sample.ttl
	$(PY) tools/validate.py \
		--shapes shapes/vehicle_reference_shapes.ttl \
		--data benchmarks/datasets/vehicle_reference/reference.ttl
	$(PY) tools/validate.py \
		--shapes shapes/equipment_shapes.ttl \
		--data benchmarks/datasets/sample_data.ttl \
		--data benchmarks/datasets/domain_tracking.ttl

dag:
	$(PY) tools/check_dependency_dag.py

test:
	$(PY) -m pytest -q

lint:
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .

versions:
	$(PY) tools/manage_ontology.py check-versions

fmt:
	.venv/bin/ruff check . --fix
	.venv/bin/ruff format .

visualize-ontology:
	$(PY) tools/visualize_ontology.py

ontology-report:
	$(PY) tools/manage_ontology.py report
	$(PY) tools/manage_ontology.py stats

benchmark:
	$(PY) tools/benchmark.py --scale 1000 --observations 3

slo:
	$(PY) tools/check_slo.py
	$(PY) tools/benchmark_e2e.py --check --entities 60 --iterations 11

align:
	$(PY) tools/manage_ontology.py align check


quality:
	$(PY) tools/check_ontology_quality.py --output build/ontology-quality.json

ontology-design:
	$(PY) tools/check_ontology_design.py --output build/ontology-design.json

profile-check:
	$(PY) tools/check_vietnam_profile.py

ci-check: lint console-frontend-check ontology-design profile-check quality versions align validate dag test

check: ci-check slo

conformance:
	$(PY) tools/check_conformance.py

project-events:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/project_events.py

project-events-follow:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/project_events.py --follow

project-events-rebuild:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/project_events.py --rebuild

project-events-verify:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/project_events.py --verify

postgres-test:
	FOUNDRY_TEST_DATABASE_URL=$${FOUNDRY_TEST_DATABASE_URL:-postgresql:///ontology_research_test} $(PY) -m pytest -q tests/test_postgres_storage.py tests/test_postgres_reference.py

oxigraph-test:
	uv run --no-project --python 3.13 --with-requirements requirements/evaluation-oxigraph.txt python -m pytest -q tests/test_oxigraph_snapshots.py tests/test_oxigraph_evaluation.py

oxigraph-eval:
	uv run --no-project --python 3.13 --with-requirements requirements/evaluation-oxigraph.txt python tools/evaluate_oxigraph.py

oxigraph-cq:
	test -d "$(JENA_HOME)"
	uv run --offline --no-project --python 3.13 --with-requirements requirements/evaluation-oxigraph.txt python tools/evaluate_oxigraph.py --cq-only "$(JENA_HOME)"

query-adapter-eval:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} uv run --no-project --python 3.13 --with-requirements requirements.txt --with-requirements requirements/evaluation-oxigraph.txt python tools/compare_query_adapters.py $(QUERY_ADAPTER_ARGS)

worldmonitor-crawl:
	$(PY) tools/crawl_worldmonitor_sources.py $(WORLDMONITOR_CRAWL_ARGS)

openwaters-vessel-crawl:
	$(PY) tools/crawl_worldmonitor_sources.py \
		--config config/openwaters_vessels.json \
		--output-root /Users/macbook/Data/ontology-research/data/openwaters \
		$(OPENWATERS_CRAWL_ARGS)

openwaters-vessel-ingest:
	$(PY) tools/ingest_openwaters_vessels.py $(OPENWATERS_INGEST_ARGS)

osm-import:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/import_osm_geofabrik.py $(OSM_IMPORT_ARGS)

osm-dedup:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/dedup_osm_entities.py --manifest "$(OSM_MANIFEST)" $(OSM_DEDUP_ARGS)

osm-rdf-export:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/export_osm_rdf.py --manifest "$(OSM_MANIFEST)" $(OSM_RDF_ARGS)

osm-oxigraph-load:
	uv run --no-project --python 3.13 --with-requirements requirements/evaluation-oxigraph.txt python tools/load_osm_oxigraph.py --manifest "$(OSM_MANIFEST)"

geoserver-up:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/manage_geoserver.py up

geoserver-down:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/manage_geoserver.py down

geoserver-status:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/manage_geoserver.py status

splink-test:
	uv run --no-project --python 3.13 --with-requirements requirements/evaluation-splink.txt python -m pytest -q tests/test_splink_evaluation.py

splink-fetch:
	uv run --no-project --python 3.13 --with-requirements requirements/evaluation-splink.txt python tools/evaluate_splink.py --fetch-data

splink-eval:
	uv run --no-project --python 3.13 --with-requirements requirements/evaluation-splink.txt python tools/evaluate_splink.py

entity-resolution-eval:
	$(PY) tools/evaluate_entity_resolution.py $(ENTITY_RESOLUTION_ARGS)

entity-resolution-cross-vocab:
	$(PY) tools/build_entity_resolution_cross_vocab_fixture.py
	$(PY) tools/evaluate_entity_resolution.py \
		--dataset vehicle_reference_cross_vocab_v1 \
		--candidate-mode shared \
		--feature-matched-control \
		--leave-one-out \
		--compact-report \
		--output benchmarks/entity_resolution/reports/vehicle-reference-cross-vocab-v1.json \
		--csv-output benchmarks/entity_resolution/reports/vehicle-reference-cross-vocab-v1.csv \
		--pareto-svg docs/evaluations/figures/vehicle-reference-cross-vocab-v1-pareto.svg \
		--pr-svg docs/evaluations/figures/vehicle-reference-cross-vocab-v1-pr.svg \
		$(ENTITY_RESOLUTION_CROSS_VOCAB_ARGS)

rdf-export-eval:
	$(PY) tools/benchmark_rdf_export.py \
		--scales 1000000 10000000 \
		--summary-path benchmarks/evaluations/reports/rdf-export-v1.json

vehicle-reference-eval:
	$(PY) tools/evaluate_vehicle_reference.py \
		--output benchmarks/evaluations/reports/vehicle-reference-pilot-v1.json

vehicle-reference-gold-eval:
	$(PY) tools/evaluate_vehicle_reference_gold.py \
		--output benchmarks/evaluations/reports/vehicle-reference-gold-v1.json \
		$(REFERENCE_GOLD_EVAL_ARGS)

vehicle-reference-reviews:
	$(PY) tools/evaluate_vehicle_reference_reviews.py $(REFERENCE_REVIEW_ARGS)

vehicle-reference-postgres-benchmark:
	$(PY) tools/benchmark_vehicle_reference_postgres.py \
		--database-url $(DATABASE_URL) $(REFERENCE_POSTGRES_BENCHMARK_ARGS)

vehicle-reference-enrichment-benchmark:
	$(PY) tools/benchmark_vehicle_reference_enrichment.py \
		--database-url $(DATABASE_URL) $(REFERENCE_ENRICHMENT_BENCHMARK_ARGS)

vehicle-reference-http-benchmark:
	$(PY) tools/benchmark_vehicle_reference_http.py $(REFERENCE_HTTP_BENCHMARK_ARGS)

vehicle-reference-diff:
	$(PY) tools/diff_vehicle_reference.py $(REFERENCE_DIFF_ARGS)

vehicle-reference-check:
	$(PY) tools/project_vehicle_reference.py --check-only

vehicle-reference-refresh:
	$(PY) tools/refresh_vehicle_reference.py $(REFERENCE_REFRESH_ARGS)

vehicle-reference-update:
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} \
		$(PY) tools/run_vehicle_reference_update.py $(REFERENCE_UPDATE_ARGS)

vehicle-reference-schedule:
	$(PY) tools/manage_vehicle_reference_schedule.py $(REFERENCE_SCHEDULE_ARGS)

vehicle-reference-status:
	$(PY) tools/vehicle_reference_status.py $(REFERENCE_STATUS_ARGS)

vehicle-reference-specs:
	$(PY) tools/build_vehicle_specifications.py $(REFERENCE_SPEC_ARGS)

faa-reference:
	$(PY) tools/build_faa_reference.py $(FAA_REFERENCE_ARGS)

global-equipment-ingest:
	$(PY) tools/ingest_global_equipment.py $(GLOBAL_EQUIPMENT_ARGS)

global-equipment-documents:
	$(PY) tools/ingest_equipment_documents.py $(GLOBAL_EQUIPMENT_DOCUMENT_ARGS)

global-equipment-diff:
	$(PY) tools/diff_vehicle_reference.py $(GLOBAL_EQUIPMENT_DIFF_ARGS)

global-equipment-entity-review:
	$(PY) tools/build_equipment_entity_review.py $(GLOBAL_EQUIPMENT_REVIEW_ARGS)

clean:
	find . -name __pycache__ -type d -exec rm -rf {} +
	rm -rf .pytest_cache

console-frontend-check:
	@if [ ! -d foundry/console/frontend/node_modules ]; then npm ci --prefix foundry/console/frontend; fi
	npm run test --prefix foundry/console/frontend
	npm run typecheck --prefix foundry/console/frontend
	npm run build --prefix foundry/console/frontend

console: console-frontend-check
	FOUNDRY_DATABASE_URL=$${FOUNDRY_DATABASE_URL:-$(DATABASE_URL)} $(PY) tools/run_console.py --port 8787

seed-console:
	$(PY) tools/seed_console_data.py

docs-setup:
	$(PY) -m pip install -r requirements-docs.txt

docs-sync:
	mkdir -p docs/generated
	cp roadmap.md docs/generated/roadmap.md
	cp CODING_CONVENTIONS.md docs/generated/conventions.md
	cp requirements/performance_slo.md docs/generated/performance_slo.md
	cp requirements/competency_questions.md docs/generated/competency_questions.md
	cp requirements/vehicle_reference_cqs.md docs/generated/vehicle_reference_cqs.md
	cp requirements/scale_targets.md docs/generated/scale_targets.md

docs-build: docs-sync
	$(PY) -m mkdocs build --strict

docs-serve: docs-sync
	$(PY) -m mkdocs serve
