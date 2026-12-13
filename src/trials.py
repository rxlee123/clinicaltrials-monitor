"""Read public study records from the ClinicalTrials.gov v2 API."""
import asyncio
import re
from datetime import date

import httpx

URL = 'https://clinicaltrials.gov/api/v2/studies'
STATUSES = ['RECRUITING', 'NOT_YET_RECRUITING', 'ACTIVE_NOT_RECRUITING', 'COMPLETED', 'ENROLLING_BY_INVITATION']
PHASES = ['EARLY_PHASE1', 'PHASE1', 'PHASE2', 'PHASE3', 'PHASE4', 'NA']
TERMS = {'condition': 'query.cond', 'intervention': 'query.intr', 'query': 'query.term', 'sponsor': 'query.lead'}


def validate(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError('Expected a JSON object')
    opts = {'statuses': ['RECRUITING'], 'phases': [], 'maxResults': 25, **raw}
    limit = opts['maxResults']
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError('maxResults must be an integer from 1 to 500')
    for key, choices in [('statuses', STATUSES), ('phases', PHASES)]:
        values = opts[key]
        if not isinstance(values, list) or any(v not in choices for v in values) or (key == 'statuses' and not values):
            raise ValueError(f'Invalid {key}')
    for key in [*TERMS, 'country', 'updatedAfter']:
        value = opts.get(key, '')
        if not isinstance(value, str):
            raise ValueError(f'{key} must be text')
        opts[key] = value.strip()
    if '"' in opts['country'] or '\\' in opts['country']:
        raise ValueError('Expected a country name')
    after = opts['updatedAfter']
    if after and date.fromisoformat(after).isoformat() != after:
        raise ValueError('Use YYYY-MM-DD')
    return opts


def params(opts):
    result = {field: opts[key] for key, field in TERMS.items() if opts[key]}
    result['filter.overallStatus'] = ','.join(opts['statuses'])
    result['sort'] = 'LastUpdatePostDate:desc'
    result['pageSize'] = min(50, opts['maxResults'])
    filters = []
    if opts['phases']:
        filters.append('(' + ' OR '.join('AREA[Phase]' + p for p in opts['phases']) + ')')
    if opts['country']:
        filters.append(f'AREA[LocationCountry]"{opts["country"]}"')
    if opts['updatedAfter']:
        filters.append(f'AREA[LastUpdatePostDate]RANGE[{opts["updatedAfter"]}, MAX]')
    if filters:
        result['filter.advanced'] = ' AND '.join(filters)
    return result


def obj(value):
    return value if isinstance(value, dict) else {}


def items(value):
    return value if isinstance(value, list) else []


def text(value):
    return value.strip() or None if isinstance(value, str) else None


def strings(value):
    return [s for v in items(value) if (s := text(v))]


def normalize(study):
    protocol = obj(obj(study).get('protocolSection'))
    ident = obj(protocol.get('identificationModule'))
    nct = text(ident.get('nctId'))
    if not nct or not re.fullmatch(r'NCT[0-9]{8}', nct):
        return None
    status = obj(protocol.get('statusModule'))
    design = obj(protocol.get('designModule'))
    enrollment = obj(design.get('enrollmentInfo'))
    count = enrollment.get('count')
    sponsor = obj(obj(protocol.get('sponsorCollaboratorsModule')).get('leadSponsor'))
    eligibility = obj(protocol.get('eligibilityModule'))
    healthy = eligibility.get('healthyVolunteers')
    locations = [v for v in items(obj(protocol.get('contactsLocationsModule')).get('locations')) if obj(v)]
    interventions = items(obj(protocol.get('armsInterventionsModule')).get('interventions'))
    return {
        'nctId': nct, 'studyUrl': f'https://clinicaltrials.gov/study/{nct}',
        'briefTitle': text(ident.get('briefTitle')), 'officialTitle': text(ident.get('officialTitle')),
        'overallStatus': text(status.get('overallStatus')), 'phases': strings(design.get('phases')),
        'studyType': text(design.get('studyType')),
        'conditions': strings(obj(protocol.get('conditionsModule')).get('conditions')),
        'interventions': [{'name': name, 'type': text(i.get('type'))} for i in interventions
                          if (name := text(obj(i).get('name')))],
        'leadSponsor': text(sponsor.get('name')), 'sponsorClass': text(sponsor.get('class')),
        'enrollmentCount': count if type(count) is int and count >= 0 else None,
        'enrollmentType': text(enrollment.get('type')),
        **{key: text(obj(status.get(key + 'Struct')).get('date'))
           for key in ('startDate', 'primaryCompletionDate', 'lastUpdatePostDate')},
        'countries': sorted(set(strings([v.get('country') for v in locations]))),
        'locationsCount': len(locations),
        'eligibilitySummary': {'sex': text(eligibility.get('sex')), 'minAge': text(eligibility.get('minimumAge')),
                               'maxAge': text(eligibility.get('maximumAge')),
                               'healthyVolunteers': healthy if isinstance(healthy, bool) else None},
        'briefSummary': text(obj(protocol.get('descriptionModule')).get('briefSummary')),
    }


def matches(row, opts):
    if row['overallStatus'] not in opts['statuses']:
        return False
    if opts['phases'] and not set(opts['phases']).intersection(row['phases']):
        return False
    if opts['country'] and opts['country'].casefold() not in {c.casefold() for c in row['countries']}:
        return False
    if opts['updatedAfter']:
        try:
            posted = date.fromisoformat(row['lastUpdatePostDate'] or '')
        except ValueError:
            return False
        if posted.isoformat() <= opts['updatedAfter']:
            return False
    return True


async def fetch(client, query):
    for attempt in range(4):
        delay = 2 ** attempt
        try:
            response = await client.get(URL, params=query)
        except httpx.TransportError:
            if attempt == 3:
                raise
        else:
            if attempt == 3 or (response.status_code != 429 and response.status_code < 500):
                response.raise_for_status()
                return response.json()
            retry = response.headers.get('Retry-After', '')
            if retry.isdecimal():
                delay = max(delay, min(60, int(retry)))
        await asyncio.sleep(delay)


async def search(raw, transport=None):
    opts = validate(raw)
    query = params(opts)
    seen, tokens, rows = set(), set(), []
    async with httpx.AsyncClient(timeout=40, transport=transport, headers={
        'User-Agent': 'ClinicalTrialsMonitor/1.0 (+https://github.com/rxlee123/clinicaltrials-monitor)'}) as client:
        while True:
            page = await fetch(client, query)
            if not isinstance(obj(page).get('studies'), list):
                raise ValueError('Unexpected ClinicalTrials.gov response')
            for study in page['studies']:
                row = normalize(study)
                if row and row['nctId'] not in seen and matches(row, opts):
                    rows.append(row)
                    seen.add(row['nctId'])
                    if len(rows) == opts['maxResults']:
                        return rows
            token = text(page.get('nextPageToken'))
            if not token:
                return rows
            if token in tokens:
                raise ValueError('Repeated nextPageToken')
            tokens.add(token)
            query['pageToken'] = token
            await asyncio.sleep(0.5)
