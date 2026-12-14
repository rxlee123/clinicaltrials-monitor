# ClinicalTrials.gov Study & Recruiting Trial Monitor

**[Run Live on Apify Store](https://apify.com/rannyx/clinicaltrials-monitor)**

[apify_monitor_client.py](https://gist.github.com/rxlee123/dc73348be760a32b989b89b13afc5f38) — zero-dependency diff alerts for all five live monitors.

Use the [Apify PPE cost calculator](https://rxlee123.github.io/tools/apify-ppe-roi-calculator.html) to estimate monthly fees from studies per run and your schedule.

Find recruiting studies or monitor changes to a research portfolio with the [ClinicalTrials.gov v2 API](https://clinicaltrials.gov/data-api/api). The Actor needs no registry API key. It returns one row per NCT ID, ordered by most recent update posting date.

## Example input

```json
{
  "condition": "diabetes",
  "statuses": ["RECRUITING"],
  "maxResults": 10
}
```

Combine `condition`, `intervention`, general `query` and lead `sponsor` search terms. Use a full `country` name such as `United States` to require a listed location there. Recruitment status applies to the overall study. Individual sites can have different availability.

- `statuses` defaults to `["RECRUITING"]`. Other options are `NOT_YET_RECRUITING`, `ACTIVE_NOT_RECRUITING`, `COMPLETED` and `ENROLLING_BY_INVITATION`.
- `phases` matches any selected phase from `EARLY_PHASE1`, `PHASE1`, `PHASE2`, `PHASE3`, `PHASE4` and `NA`. Omit to include records with no phase.
- `updatedAfter` requires a last update posted strictly after the given `YYYY-MM-DD` date. For daily monitoring, schedule runs with an overlapping date range and deduplicate by `nctId` and `lastUpdatePostDate` downstream. The Actor keeps no cross-run state.
- `maxResults` accepts 1–500 and defaults to 25. Narrow the search if you reach the cap.

## Dataset

Export JSON to preserve lists of conditions, countries, phases, intervention names and types, and the eligibility summary. Each record also includes titles, study type and status, sponsor and class, enrollment count and type, location count, dates, a summary and the registry link. Dates retain registry precision. Missing values appear as null or empty collections. See the [dataset view](.actor/dataset_schema.json).

The Apify event `study-found` costs $0.003 per returned study when Pay Per Event is enabled. Local and non-PPE runs skip event charging.

## Run locally

Use Python 3.13 and a virtual environment.

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
mkdir -p storage/key_value_stores/default
printf '%s\n' '{"condition":"diabetes","maxResults":10}' > storage/key_value_stores/default/INPUT.json
python -m src.main
```

The Apify SDK writes local results to `storage/datasets/default/`. Tests use simulated HTTP responses.

## Source and license

Data comes from [ClinicalTrials.gov](https://clinicaltrials.gov/), maintained by the US National Library of Medicine. Check the linked record for current information and review the [registry terms](https://clinicaltrials.gov/about-site/terms-conditions). This independent tool provides registry information only. Consult a qualified clinician for medical decisions. The MIT license covers the code.
