# OpenSea — GlobalGrid2050 marine data

OpenSea is the maritime data producer for GridAtlas, SatNav, VEDIC and Kuiper. GridAtlas remains the worldwide map and SatNav the shared positioning/navigation engine. Do not build a second user-facing satnav or duplicate the terrestrial estate.

Phase 1 ingests the OpenStreetMap seamark tags used by OpenSeaMap, using small Geofabrik regional PBF extracts. It is not an import of every OpenSeaMap rendered layer. No scraping or bulk downloading public map tiles. No marine route is certified or inferred from these data.

## Run
```sh
python -m pip install -r requirements.txt
# Install osmium-tool via your OS package manager.
python -m unittest discover -s tests -v
python scripts/build_marine.py --region isle-of-wight --region hampshire --snapshot local-001 --out output
```

GitHub Actions runs tests on pull requests and builds the two-region pilot on main, on demand and weekly. The bounded pilot publishes only after validation; outputs are immutable version directories and one current manifest updated in the same commit. Large source PBFs are temporary, never committed. Git push is non-forced. A failed build cannot replace the last valid manifest.

- [Programme and handover](docs/PROGRAMME.md)
- [Data contract](docs/DATA_CONTRACT.md)
- [Source registry](config/regions.json)
- [Pipeline](scripts/build_marine.py)
- [Workflow](.github/workflows/marine.yml)

Current data pointer: `data/current.json` (created only by a successful live build). An absent pointer means not yet published. Each version includes regional Parquet and GeoJSON and the deduplicated regional union. Use the manifest's exact file paths and digests, not guessed URLs.

## Data licence and safety

Derived OSM data: © OpenStreetMap contributors, ODbL 1.0: https://www.openstreetmap.org/copyright and https://opendatacommons.org/licenses/odbl/1-0/. Geofabrik supplies the regional extracts. OpenSeaMap renders many of the same nautical tags: https://openseamap.org/. Display attribution wherever data is shown. No code licence is implied by the data licence.

Community-mapped data may be incomplete, stale or wrong. Not for navigation, collision avoidance, pilotage, under-keel clearance, emergency use or electrical design. A point or line does not establish a safe passage, depth, access right, or navigable water. Never substitute these layers for official charts, notices and professional navigation.
