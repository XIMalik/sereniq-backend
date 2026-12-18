# EFIOVA assessment instruments

EFIOVA instruments are delivered through the existing `forms` app. Everything is additive: legacy forms,
submissions and access keys behave as before.

## Models (`forms/models.py`)

| Model | Purpose |
|---|---|
| `Form` | One instrument at one version and tier. New fields: `instrument_code` (EPA, WDAI, OCEI, CRI, CPDA, EILL, ESS), `instrument_name`, `version`, `respondent_role`, `reference_period`, `instructions`, `privacy_notice`, `scale_type`, `na_option`, `is_attributable`. A form is EFIOVA when `instrument_code` is set. Tier is `Form.type` (`sub` = full, `pilot`); `package_tier` is derived from it. Unique on `(instrument_code, version, type)`. |
| `Question` | Adds `item_number`, `item_code` (e.g. `EPA-F-03`, `EPA-P-02`), `dimension`, `construct_key` (the FULL item code, shared by a pilot item and its full equivalent), `polarity`. |
| `QuestionOption` | Per question. Adds `numeric_value` (1-5, NULL for N/A) and `is_not_applicable`. |
| `Answer` | Adds `numeric_value` and `is_not_applicable`. Scoring reads only these, never `answer_text`. |
| `Organisation` | Minimal client entity (name). |
| `AssessmentCampaign` | One run for one organisation: tier, forms, dates, status, `min_group_size` (default 5), `group_labels` (JSON list), optional `pilot_request` link. |
| `AccessKey` | Adds `campaign`, `form`, `group_label`, `is_single_use`, `used_at`. |
| `Submission` | Adds `campaign`, `group_label`, `process_name` (CPDA only), `consent_acknowledged`. |

**Version freeze.** Once an EFIOVA form has submissions, its questions, options, and core fields cannot be
changed or deleted (model layer, API returns 409, admin is read-only). Publish a change as a new `Form`
with a new `version`. Bulk `QuerySet.update()` and raw SQL bypass this.

## Seeding

```
python manage.py migrate
python manage.py seed_efiova [--created-by admin@example.com]
```

Creates or updates 14 forms (7 full v2.1, 7 pilot) from `forms/fixtures/efiova/instruments.json`.
- Fails loudly unless counts match: full 10/18/12/18/12/18/12 = 100, pilot 7/6/8/6/8/6/6 = 47 (expected
  counts and versions are hardcoded in the command, not read from the fixture).
- Idempotent: unchanged forms are not touched. Runs in one transaction.
- Refuses to change a form that already has submissions (publish a new version instead).
- Forms are `form_type='assessment'`, `order` 101-107. "Who should complete this" is stored at the top of `instructions`.

The fixture wording was transcribed from the PDF packages. 17 of the 47 pilot items are worded slightly
differently from the full item they map to (see `wording_identical` in comparison output).

## Endpoints (token auth)

| Endpoint | Access |
|---|---|
| `/api/organisations/` (CRUD), `/api/organisations/{id}/results/?form=` | read: staff/admin, write: admin |
| `/api/campaigns/` (CRUD) | read: staff/admin, write: admin |
| `POST /api/campaigns/{id}/access-keys/` `{form, count<=500, group_label?, expires_in_days?}` | admin; issues single-use keys |
| `GET /api/campaigns/{id}/access-keys/` | admin; used/unused only, no timestamps |
| `GET /api/campaigns/{id}/results/?form=` | staff/admin |
| `GET /api/campaigns/{id}/compare/?with=<campaign>&instrument=<code>` | staff/admin; pilot vs full |
| `GET /api/campaigns/{id}/export/?form=` | staff/admin; anonymised CSV |

CPDA and EILL are **attributable**: their results, comparison and export are admin-only and labelled.

**Not implemented:** the public key-based respondent API (`/api/assessments/{key}/` and `/submit/`, Phase 3)
was deferred. Until it exists, nothing writes consent-checked EFIOVA submissions, and the legacy
`/api/forms/{id}/submit/` refuses EFIOVA forms. Campaign keys are also not yet restricted to their own
campaign in the legacy `/api/forms/` listing.

Existing quirk (unchanged): `FormViewSet` only finds forms the `X-ACCESS-KEY` header grants, even for admins.

## Privacy

- `Submission` has no IP or user-agent field. It records `access_key` (admin-only, never in any API) except when that would identify one person: a single-use key on an anonymous instrument is never linked. Reusable keys and attributable forms (EILL, CPDA, labs) are linked. `submitted_by` is forced to NULL for non-attributable forms.
- Submission timestamps of non-attributable forms are coarsened to the day; keys expose only used/unused.
- No per-individual score is computed or exposed. Per-respondent dimension means exist only transiently
  while aggregating.
- Small groups (n < `min_group_size`) are suppressed with no numbers and pooled into the total.
  **Complementary suppression** hides the smallest visible group too when the pooled suppressed groups
  would otherwise be recoverable as `total - visible`. Applied at submission level and again for every
  item and dimension.
- CSV export: no ids, shuffled rows, month not day, small groups pooled as `SUPPRESSED`, 409 if the total is
  too small, spreadsheet-formula text neutralised.
- Limitation: the organisation-wide total is not reconciled with separately requested campaign reports;
  someone holding both could subtract one from the other. It uses the strictest `min_group_size` involved.
- Limitation: CPDA `process_name` is exported as given (attributable, admin-only form).

## Scoring: PROVISIONAL

All rules are placeholders until Sereniq supplies the official methodology, and every computed output carries
`"scoring_status": "provisional"`. They live in `SCORING_CONFIG` in `forms/scoring.py`.

- Item risk: negative polarity = raw value; positive polarity = 6 - raw. Higher = more risk. N/A excluded.
- Polarity: agreement items positive except EPA full 3, 7 and pilot 2, 5 (negative); all frequency items
  (WDAI, OCEI, CPDA) negative; CRI "do not" items stay positive.
- Dimension score (per respondent, internal only) = mean of answered items; null if < 50% of the dimension's
  items were answered.
- Aggregates per campaign x form x group, and total: `n`, `mean`, sample `sd`, response distribution,
  `na_count`, `pct_unfavourable` (risk >= 4). Dimension aggregates also report `insufficient_answers`.
- Dimension and item-to-dimension mapping, and the pilot-to-full item mapping, are in the fixture.
- Cross-tier comparison matches by `construct_key` and dimension and flags: versions differ (v1.x vs v2.1),
  pilot reference periods are looser, pilot dimensions use fewer items, and per-item `wording_identical`.

## Access keys for a custom set of forms

- `AccessKey.forms` (many-to-many) is the set of forms a key opens. If it is non-empty the key opens exactly those forms
  (any tier) and the pilot/sub flags are ignored. If it is empty the key behaves as before (all forms of its tier flags).
- `Form.form_group` says who should answer a form: `employees` (EPA, WDAI, OCEI), `visibility_staff` (CRI),
  `process_owners` (CPDA), `executives` (EILL), `invited_employees` (ESS). It is not frozen wording, so it can change
  after submissions exist. `seed_efiova` sets it.
- Creating keys (admin only): `POST /api/access-keys/generate/` or `POST /api/admin/access-keys/generate_key/` with
  `company_name` and any of `form_ids`, `form_groups`, `form_type` (limits groups to `pilot` or `sub`).
  `PATCH /api/admin/access-keys/{id}/assign_forms/` replaces a key's forms; an empty list reverts it to tier access.
- Reading: `GET /api/forms/` (header `X-ACCESS-KEY`) returns only the key's forms; add `?form_group=executives` to narrow.
  `POST /api/forms/validate_key/` returns the key's forms with their groups.

## Respondent API (public, key-based)

- `GET /api/assessments/<key>/` returns the forms the key opens, with questions and options (no scoring metadata).
  Optional `?form_group=`. `GET /api/assessments/<key>/forms/<id>/` returns one.
- `POST /api/assessments/<key>/forms/<id>/submit/` with
  `{"consent_acknowledged": true, "process_name": "", "answers": [{"question": 1, "option": 4}, ...]}`.
  A scale answer is `option` (id), or `numeric_value` (1-5), or `is_not_applicable: true`. Free text uses `answer_text`
  (max 5000 characters). Required questions must be answered; duplicates, unknown questions and bad options return 400
  and nothing is written. Consent is mandatory. `process_name` is CPDA only.
- Invalid, expired, inactive or used keys return 403. A form outside the key returns 404.
- Campaign keys (single-use) open only their campaign's form while the campaign is active; the group label comes from the
  key and is stored on the submission; the key is marked used (date only) in the same transaction. Other keys can be
  reused by any number of respondents and their submissions are not attached to a campaign, so they do not appear in
  campaign reports.
- Submissions store no IP or user agent and are never linked to a logged-in user. The key is stored only as described under Privacy above. Throttled: 120 reads/min and
  20 submissions/hour per IP (`DEFAULT_THROTTLE_RATES` in settings).

## EILL Deep-Dive scenario labs

`EILL-LAB-A` (Capacity Collision, anchor) and `EILL-LAB-B` (Evidence Reversal Under Operating Pressure, rotating) are
free-text forms (`scale_type = open_text`, group `executives`, attributable) seeded from `scenario_labs.json`. Each has
six decision-record questions (mapped to the six EILL dimensions) and an optional facilitator-injects question. Part A of
the deep-dive is the existing EILL full form (identical 18 items). Answers are only recorded; they are not scored or
aggregated, and the reporting endpoints say so. A rotating scenario is a new lab form version assigned to the key.
Assign `EILL` + both labs to one key to run the deep-dive.

## Who each form is for (`Form.intended_for`)

`intended_for` is a **list of departments**, each with the condition from the allocation guide's cross-reference table where
there is one:

```json
"intended_for": ["HR (process-linked)", "Operations", "Legal and Compliance (only if process-linked)"]
```

Departments where the table says n/a are left out. Pilot and full forms of an instrument share the list; the scenario labs use
EILL's. There are ten departments (`forms.Role`, shown as **Departments** in the admin), and each form's list is edited in the
**Intended for** table on its admin page. `GET /api/forms/role_options/` lists the active departments.
`allocation_guidance` holds the guide's wording and is also returned by the form APIs.

`seed_efiova` fills these in only while a form has none, so admin changes survive a re-seed.

## Department keys (`AccessKey.department`)

A key may be for one department. Set it in the admin, or send `department` (a slug from `GET /api/forms/role_options/`) to
either key-generation API. The key then returns only that department in `intended_for` (still a list), adds `department` to the
`/api/assessments/<key>/` and `validate_key` responses, and never opens a form that doesn't apply to it. Assigning such a form
is rejected. A key without a department behaves as before.

Keys are reusable until they expire or are deactivated, unless `is_single_use` is set: then the first submission uses it up.

## Campaign keys and shared use

Choose a campaign when creating a key and its company and package tier come from the campaign. Forms are picked per key
from the campaign's forms (`form_ids` on the campaign `access-keys` endpoint); a key with none picked opens all of them. The key's department is the group label in reports; forms that don't apply to it are left out.
Keys are shared: many people can submit many forms with one key. Without a campaign, pick the company (organisation), then
forms. Rate limits are per key and IP address (300 reads a minute, 500 submissions an hour).
