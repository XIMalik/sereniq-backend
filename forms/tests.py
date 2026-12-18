import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from .models import (
    AccessKey, Answer, AssessmentCampaign, Form, FormLockedError, Organisation,
    Question, QuestionOption, Submission,
)

User = get_user_model()


class EfiovaModelTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('admin@example.com', 'pw', name='Admin', role='admin')

    def make_form(self, code='EPA', version='2.1', type_='sub', attributable=False, order=101):
        form = Form.objects.create(
            title=f'{code} {version}', form_type='assessment', type=type_, order=order,
            instrument_code=code, version=version, scale_type='agreement',
            is_attributable=attributable, created_by=self.user,
        )
        q = Question.objects.create(form=form, question_text='Q1', question_type='likert', item_number=1,
                                    item_code=f'{code}-F-01', polarity='positive', required=True)
        QuestionOption.objects.create(question=q, value='Agree', numeric_value=4)
        return form, q


class VersioningRuleTests(EfiovaModelTestBase):
    def test_unique_instrument_version_tier(self):
        self.make_form()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_form(order=102)
        # a different version or tier is fine
        self.make_form(version='2.2', order=103)
        self.make_form(type_='pilot', order=104)

    def test_legacy_forms_exempt_from_unique_constraint(self):
        for order in (1, 2):
            Form.objects.create(title='Legacy', form_type='survey', type='sub', order=order, created_by=self.user)

    def test_package_tier_derived_from_type(self):
        self.assertEqual(self.make_form()[0].package_tier, 'full')
        self.assertEqual(self.make_form(type_='pilot', order=102)[0].package_tier, 'pilot')

    def test_form_with_submissions_is_locked(self):
        form, q = self.make_form()
        # editable before any submission
        q.question_text = 'Edited'
        q.save()
        Submission.objects.create(form=form)

        q.question_text = 'Edited again'
        with self.assertRaises(FormLockedError):
            q.save()
        with self.assertRaises(FormLockedError):
            Question.objects.create(form=form, question_text='New', question_type='likert')
        with self.assertRaises(FormLockedError):
            QuestionOption.objects.create(question=q, value='Disagree', numeric_value=2)
        # pre_delete runs inside Django's atomic block, so isolate each in a savepoint
        with self.assertRaises(FormLockedError), transaction.atomic():
            q.options.first().delete()
        with self.assertRaises(FormLockedError), transaction.atomic():
            q.delete()
        form.version = '2.2'
        with self.assertRaises(FormLockedError):
            form.save()
        with self.assertRaises(FormLockedError), transaction.atomic():
            Form.objects.filter(pk=form.pk).delete()
        self.assertTrue(Form.objects.filter(pk=form.pk).exists())
        self.assertEqual(form.questions.count(), 1)

    def test_legacy_form_with_submissions_stays_editable(self):
        form = Form.objects.create(title='Legacy', form_type='survey', created_by=self.user)
        q = Question.objects.create(form=form, question_text='Q', question_type='text')
        Submission.objects.create(form=form)
        q.question_text = 'Edited'
        q.save()
        form.title = 'Renamed'
        form.save()


class AnswerConstraintTests(EfiovaModelTestBase):
    def test_numeric_value_range_and_na_exclusive(self):
        form, q = self.make_form()
        sub = Submission.objects.create(form=form)
        for kwargs in ({'numeric_value': 0}, {'numeric_value': 6}, {'numeric_value': 3, 'is_not_applicable': True}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                Answer.objects.create(submission=sub, question=q, answer_text='x', **kwargs)
        Answer.objects.create(submission=sub, question=q, answer_text='N/A', is_not_applicable=True)


class PrivacyTests(EfiovaModelTestBase):
    def test_non_attributable_submission_stores_no_identity_and_coarse_time(self):
        form, _ = self.make_form(code='EPA')
        sub = Submission.objects.create(form=form, submitted_by=self.user)
        sub.refresh_from_db()
        self.assertIsNone(sub.submitted_by)
        self.assertEqual((sub.submitted_at.hour, sub.submitted_at.minute, sub.submitted_at.second), (0, 0, 0))

    def test_submission_model_has_no_key_ip_or_user_agent_fields(self):
        names = {f.name for f in Submission._meta.get_fields()}
        self.assertFalse(names & {'key', 'ip_address', 'ip', 'user_agent'})  # access_key is allowed; see KeyAttributionTests

    def test_legacy_submission_unchanged(self):
        form = Form.objects.create(title='Legacy', form_type='survey', created_by=self.user)
        sub = Submission.objects.create(form=form, submitted_by=self.user)
        self.assertEqual(sub.submitted_by, self.user)
        self.assertNotEqual(sub.submitted_at.time().replace(microsecond=0).isoformat(), '00:00:00')


class CampaignAndKeyTests(EfiovaModelTestBase):
    def test_single_use_key_invalid_after_use(self):
        key = AccessKey.objects.create(is_single_use=True)
        self.assertTrue(key.is_valid())
        key.used_at = timezone.now()
        key.save()
        self.assertFalse(key.is_valid())

    def test_legacy_key_unaffected(self):
        key = AccessKey.objects.create(company_name='Acme')
        key.used_at = timezone.now()
        self.assertTrue(key.is_valid())

    def test_campaign_open_window_and_group_validation(self):
        org = Organisation.objects.create(name='Acme')
        today = timezone.localdate()
        c = AssessmentCampaign.objects.create(
            organisation=org, name='Pilot', package_tier='pilot', status='active',
            start_date=today - timedelta(days=1), end_date=today + timedelta(days=1),
            group_labels=['Ops', 'Sales'],
        )
        self.assertTrue(c.is_open())
        c.status = 'closed'
        self.assertFalse(c.is_open())
        c.status, c.group_labels = 'active', ['Ops', 'Ops']
        with self.assertRaises(Exception):
            c.full_clean()

    def test_submission_group_label_must_belong_to_campaign(self):
        org = Organisation.objects.create(name='Acme')
        form, _ = self.make_form()
        c = AssessmentCampaign.objects.create(organisation=org, name='C', package_tier='full', group_labels=['Ops'])
        c.forms.add(form)
        sub = Submission(form=form, campaign=c, group_label='Ops')
        sub.full_clean()
        sub.group_label = 'Unknown'
        with self.assertRaises(Exception):
            sub.full_clean()


# ---- seed_efiova ------------------------------------------------------------------------------
import copy
import json
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError

from .management.commands.seed_efiova import FIXTURE_PATH


class SeedEfiovaTests(EfiovaModelTestBase):
    def seed(self, **kwargs):
        out = StringIO()
        call_command('seed_efiova', stdout=out, **kwargs)
        return out.getvalue()

    def efiova(self):
        return Form.objects.exclude(instrument_code='').exclude(instrument_code__startswith='EILL-LAB')

    def test_seed_creates_14_forms_100_full_and_47_pilot_items(self):
        self.seed()
        self.assertEqual(self.efiova().count(), 14)
        self.assertEqual(Question.objects.filter(form__type='sub').exclude(form__instrument_code='').exclude(form__instrument_code__startswith='EILL-LAB').count(), 100)
        self.assertEqual(Question.objects.filter(form__type='pilot').exclude(form__instrument_code='').count(), 47)

    def test_seed_is_idempotent(self):
        self.seed()
        before = (Form.objects.count(), Question.objects.count(), QuestionOption.objects.count())
        ids = set(Question.objects.values_list('id', flat=True))
        out = self.seed()
        self.assertEqual(before, (Form.objects.count(), Question.objects.count(), QuestionOption.objects.count()))
        self.assertEqual(ids, set(Question.objects.values_list('id', flat=True)))  # rows untouched
        self.assertIn('16 unchanged', out)

    def test_options_and_metadata(self):
        self.seed()
        cri = Form.objects.get(instrument_code='CRI', type='sub')
        q = cri.questions.get(item_number=13)
        self.assertEqual(q.polarity, 'positive')
        self.assertEqual(q.construct_key, 'CRI-F-13')
        opts = list(q.options.order_by('id').values_list('value', 'numeric_value', 'is_not_applicable'))
        self.assertEqual(opts[0], ('Strongly Disagree', 1, False))
        self.assertEqual(opts[-1], ('Not enough visibility', None, True))
        epa_p = Form.objects.get(instrument_code='EPA', type='pilot')
        self.assertEqual(epa_p.questions.get(item_number=2).construct_key, 'EPA-F-03')
        self.assertEqual(epa_p.questions.get(item_number=2).polarity, 'negative')
        self.assertEqual(epa_p.questions.get(item_number=1).options.count(), 6)  # 5 scale points + Not enough visibility
        wdai = Form.objects.get(instrument_code='WDAI', type='sub')
        self.assertTrue(all(q.polarity == 'negative' for q in wdai.questions.all()))
        self.assertTrue(Form.objects.get(instrument_code='CPDA', type='pilot').is_attributable)
        self.assertFalse(Form.objects.get(instrument_code='ESS', type='pilot').is_attributable)

    def test_refuses_to_change_form_with_submissions(self):
        self.seed()
        form = Form.objects.get(instrument_code='EPA', type='sub')
        Submission.objects.create(form=form)

        data = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
        for inst in data['instruments']:
            if inst['instrument_code'] == 'EPA' and inst['package_tier'] == 'full':
                inst['items'][0]['text'] = 'Changed wording.'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.json'
            path.write_text(json.dumps(data))
            with self.assertRaisesMessage(CommandError, 'already has submissions'):
                self.seed(fixture=str(path))
        self.assertNotEqual(form.questions.get(item_number=1).question_text, 'Changed wording.')

        self.assertIn('16 unchanged', self.seed())  # identical fixture is fine even with submissions

    def test_updates_form_without_submissions(self):
        self.seed()
        form = Form.objects.get(instrument_code='EPA', type='sub')
        q = form.questions.get(item_number=1)
        q.question_text = 'tampered'
        q.save()
        self.assertIn('1 updated', self.seed())
        self.assertNotEqual(form.questions.get(item_number=1).question_text, 'tampered')

    def test_fixture_count_mismatch_fails_loudly(self):
        data = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
        broken = copy.deepcopy(data)
        broken['instruments'][0]['items'].pop()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.json'
            path.write_text(json.dumps(broken))
            with self.assertRaisesMessage(CommandError, 'expected 10 items, found 9'):
                self.seed(fixture=str(path))
        self.assertEqual(self.efiova().count(), 0)

    def test_requires_admin_user(self):
        User.objects.all().delete()
        with self.assertRaisesMessage(CommandError, 'No admin user'):
            self.seed()


# ---- scoring, suppression and reporting ---------------------------------------------------------
from rest_framework.test import APIClient

from .scoring import (
    NA, REASON_COMPLEMENTARY, REASON_SMALL, aggregate_campaign_form, aggregate_organisation_form,
    dimension_score, item_risk_score, plan_suppression,
)


class ReportingTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user('admin@example.com', 'pw', name='Admin', role='admin')
        cls.staff = User.objects.create_user('staff@example.com', 'pw', name='Staff', role='staff')
        call_command('seed_efiova', stdout=StringIO())
        cls.org = Organisation.objects.create(name='Acme')
        cls.epa = Form.objects.get(instrument_code='EPA', type='sub')
        cls.wdai_full = Form.objects.get(instrument_code='WDAI', type='sub')
        cls.wdai_pilot = Form.objects.get(instrument_code='WDAI', type='pilot')
        cls.cpda = Form.objects.get(instrument_code='CPDA', type='sub')

    def campaign(self, forms, tier='full', min_size=5, labels=('A', 'B', 'C'), **kwargs):
        c = AssessmentCampaign.objects.create(
            organisation=self.org, name=f'{tier} campaign', package_tier=tier, min_group_size=min_size,
            group_labels=list(labels), status='active', **kwargs)
        c.forms.set(forms)
        return c

    def submit(self, form, campaign, group, values=None, default=3):
        """Create a submission. `values` maps item_number -> 1..5 or 'NA'."""
        values = values or {}
        sub = Submission.objects.create(form=form, campaign=campaign, group_label=group, consent_acknowledged=True)
        rows = []
        for q in form.questions.all():
            v = values.get(q.item_number, default)
            na = v == 'NA'
            rows.append(Answer(submission=sub, question=q, answer_text='NA' if na else str(v),
                               numeric_value=None if na else v, is_not_applicable=na))
        Answer.objects.bulk_create(rows)
        return sub

    def submit_many(self, form, campaign, group, n, **kwargs):
        for _ in range(n):
            self.submit(form, campaign, group, **kwargs)

    @staticmethod
    def item(result_cell, code):
        return next(i for i in result_cell['items'] if i['item_code'] == code)

    @staticmethod
    def group(result, label):
        return next(g for g in result['groups'] if g['group_label'] == label)


class ScoringRuleTests(ReportingTestBase):
    def test_polarity_flip_and_na_excluded(self):
        self.assertEqual(item_risk_score('positive', 4), 2)
        self.assertEqual(item_risk_score('positive', 1), 5)
        self.assertEqual(item_risk_score('negative', 4), 4)
        self.assertEqual(item_risk_score('negative', 1), 1)
        self.assertIsNone(item_risk_score('positive', None))

    def test_dimension_score_null_below_half_answered(self):
        self.assertIsNone(dimension_score([4], 3))              # 1 of 3 answered
        self.assertIsNone(dimension_score([None, None, 2], 3))  # N/A does not count as answered
        self.assertEqual(dimension_score([4, None], 2), 4)      # exactly 50% is enough
        self.assertEqual(dimension_score([2, 4, 3], 3), 3)

    def test_item_and_dimension_aggregates(self):
        c = self.campaign([self.epa])
        # EPA item 1 is positive (agree = healthy), item 3 negative; item 1 & 4 form the "capacity" dimension
        for v in (1, 2, 4, 5, 5):
            self.submit(self.epa, c, 'A', {1: v, 3: v})
        result = aggregate_campaign_form(c, self.epa)
        self.assertEqual(result['scoring_status'], 'provisional')
        total = result['total']
        self.assertEqual(total['n_submissions'], 5)
        i1, i3 = self.item(total, 'EPA-F-01'), self.item(total, 'EPA-F-03')
        # positive item: risk = 6 - raw -> 5,4,2,1,1  mean 2.6
        self.assertEqual(i1['mean'], 2.6)
        self.assertEqual(i1['pct_unfavourable'], 40.0)   # risk >= 4: two of five
        self.assertEqual(i1['distribution'], {'1': 1, '2': 1, '3': 0, '4': 1, '5': 2})
        # negative item: risk = raw -> 1,2,4,5,5 mean 3.4
        self.assertEqual(i3['mean'], 3.4)
        self.assertEqual(i3['pct_unfavourable'], 60.0)
        self.assertEqual(i1['sd'], round(statistics_sd([5, 4, 2, 1, 1]), 2))
        cap = next(d for d in total['dimensions'] if d['dimension'] == 'capacity')
        self.assertEqual(cap['n'], 5)
        self.assertEqual(cap['item_count'], 2)

    def test_na_excluded_from_item_stats_and_counted(self):
        ocei = Form.objects.get(instrument_code='OCEI', type='sub')
        c = self.campaign([ocei], min_size=2)  # 4 answered would otherwise fall under the default minimum of 5
        for v in (2, 3, 4, 5, 'NA', 'NA'):
            self.submit(ocei, c, 'A', {1: v})
        item = self.item(aggregate_campaign_form(c, ocei)['total'], 'OCEI-F-01')
        self.assertEqual((item['n'], item['na_count'], item['mean']), (4, 2, 3.5))

    def test_dimension_insufficient_answers_excluded(self):
        c = self.campaign([self.wdai_full], min_size=2)
        # cognitive_load = items 1-3; two respondents answer only one item (N/A for 2 and 3)
        self.submit_many(self.wdai_full, c, 'A', 5, values={2: 'NA', 3: 'NA'})
        self.submit_many(self.wdai_full, c, 'A', 2)
        dim = next(d for d in aggregate_campaign_form(c, self.wdai_full)['total']['dimensions']
                   if d['dimension'] == 'cognitive_load')
        self.assertEqual(dim['n'], 2)
        self.assertEqual(dim['insufficient_answers'], 5)

    def test_no_individual_level_data_in_results(self):
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 6)
        blob = json.dumps(aggregate_campaign_form(c, self.epa))
        for word in ('submission_id', 'respondent', 'user', 'key'):
            self.assertNotIn(word, blob.replace('construct_key', ''))


def statistics_sd(values):
    import statistics
    return statistics.stdev(values)


class SuppressionTests(ReportingTestBase):
    def test_plan_suppression_small_group_and_complementary(self):
        # one small group would be recoverable as total - visible, so the smallest visible group joins it
        supp, reasons, total = plan_suppression({'A': 3, 'B': 5, 'C': 8}, 5)
        self.assertEqual(supp, {'A', 'B'})
        self.assertEqual(reasons, {'A': REASON_SMALL, 'B': REASON_COMPLEMENTARY})
        self.assertFalse(total)

    def test_plan_suppression_no_complementary_when_pool_is_large_enough(self):
        supp, _, _ = plan_suppression({'A': 3, 'B': 3, 'C': 8}, 5)
        self.assertEqual(supp, {'A', 'B'})   # pooled residual of 6 is safe
        supp, _, _ = plan_suppression({'A': 5, 'B': 6}, 5)
        self.assertEqual(supp, set())

    def test_plan_suppression_total_too_small(self):
        supp, _, total = plan_suppression({'A': 2, 'B': 2}, 5)
        self.assertTrue(total)
        self.assertEqual(supp, {'A', 'B'})

    def test_suppressed_group_has_no_numbers(self):
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 3)
        self.submit_many(self.epa, c, 'B', 6)
        self.submit_many(self.epa, c, 'C', 9)
        result = aggregate_campaign_form(c, self.epa)
        a, b, cc = (self.group(result, x) for x in 'ABC')
        self.assertEqual(a, {'group_label': 'A', 'suppressed': True, 'reason': REASON_SMALL})
        # B is the smallest visible group; hiding only A would let total - B - C recover A
        self.assertEqual(b, {'group_label': 'B', 'suppressed': True, 'reason': REASON_COMPLEMENTARY})
        self.assertFalse(cc['suppressed'])
        self.assertEqual(cc['n_submissions'], 9)
        self.assertEqual(result['total']['n_submissions'], 18)

    def test_complementary_case_cannot_recover_suppressed_group(self):
        """total - sum(visible groups) must never be a pool smaller than min_group_size."""
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 2)
        self.submit_many(self.epa, c, 'B', 7)
        self.submit_many(self.epa, c, 'C', 5)
        result = aggregate_campaign_form(c, self.epa)
        visible = sum(g['n_submissions'] for g in result['groups'] if not g['suppressed'])
        residual = result['total']['n_submissions'] - visible
        self.assertGreaterEqual(residual, c.min_group_size)

    def test_total_suppressed_when_below_minimum(self):
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 2)
        self.submit_many(self.epa, c, 'B', 2)
        result = aggregate_campaign_form(c, self.epa)
        self.assertEqual(result['total'], {'suppressed': True, 'reason': REASON_SMALL})
        self.assertTrue(all(g['suppressed'] for g in result['groups']))

    def test_item_level_suppression_with_complementary(self):
        ocei = Form.objects.get(instrument_code='OCEI', type='sub')
        c = self.campaign([ocei])
        # group A: 6 submissions but only 3 answer item 1; group B: 6 answer it
        for i in range(6):
            self.submit(ocei, c, 'A', {1: 'NA' if i < 3 else 3})
        self.submit_many(ocei, c, 'B', 6)
        result = aggregate_campaign_form(c, ocei)
        a_item = self.item(self.group(result, 'A'), 'OCEI-F-01')
        b_item = self.item(self.group(result, 'B'), 'OCEI-F-01')
        self.assertEqual(a_item['reason'], REASON_SMALL)
        self.assertTrue(b_item['suppressed'] and b_item['reason'] == REASON_COMPLEMENTARY)
        self.assertNotIn('mean', a_item)
        self.assertEqual(self.item(result['total'], 'OCEI-F-01')['n'], 9)
        # other items in the same groups are unaffected
        self.assertFalse(self.item(self.group(result, 'A'), 'OCEI-F-02')['suppressed'] if 'suppressed' in
                         self.item(self.group(result, 'A'), 'OCEI-F-02') else False)

    def test_organisation_total_pools_campaigns(self):
        c1 = self.campaign([self.epa])
        c2 = self.campaign([self.epa])
        self.submit_many(self.epa, c1, 'A', 3)
        self.submit_many(self.epa, c2, 'A', 3)
        result = aggregate_organisation_form(self.org, self.epa)
        self.assertNotIn('groups', result)
        self.assertEqual(result['total']['n_submissions'], 6)


class ReportingApiTests(ReportingTestBase):
    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_unauthenticated_and_nonstaff_blocked(self):
        c = self.campaign([self.epa])
        self.assertEqual(APIClient().get(f'/api/campaigns/{c.id}/results/').status_code, 401)
        member = User.objects.create_user('m@example.com', 'pw', name='M', role='team_member')
        self.assertEqual(self.client_for(member).get(f'/api/campaigns/{c.id}/results/').status_code, 403)

    def test_attributable_results_admin_only(self):
        c = self.campaign([self.epa, self.cpda])
        self.submit_many(self.cpda, c, 'A', 6)
        self.submit_many(self.epa, c, 'A', 6)
        staff, admin = self.client_for(self.staff), self.client_for(self.admin)

        listing = staff.get(f'/api/campaigns/{c.id}/results/').json()['results']
        restricted = [r for r in listing if r.get('restricted')]
        self.assertEqual([r['form']['instrument_code'] for r in restricted], ['CPDA'])
        self.assertTrue(any(r['form']['instrument_code'] == 'EPA' and 'total' in r for r in listing))
        self.assertEqual(staff.get(f'/api/campaigns/{c.id}/results/?form={self.cpda.id}').status_code, 403)
        self.assertEqual(staff.get(f'/api/campaigns/{c.id}/export/?form={self.cpda.id}').status_code, 403)

        full = admin.get(f'/api/campaigns/{c.id}/results/?form={self.cpda.id}').json()['results'][0]
        self.assertTrue(full['attributable'])
        self.assertIn('attributable_notice', full)
        self.assertEqual(full['scoring_status'], 'provisional')

    def test_only_admin_can_write(self):
        body = {'organisation': self.org.id, 'name': 'New', 'package_tier': 'full', 'forms': [self.epa.id],
                'group_labels': ['A', 'B']}
        self.assertEqual(self.client_for(self.staff).post('/api/campaigns/', body, format='json').status_code, 403)
        res = self.client_for(self.admin).post('/api/campaigns/', body, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()['min_group_size'], 5)

    def test_campaign_validation(self):
        admin = self.client_for(self.admin)
        base = {'organisation': self.org.id, 'name': 'X', 'package_tier': 'pilot', 'forms': [self.epa.id]}
        self.assertEqual(admin.post('/api/campaigns/', base, format='json').status_code, 400)  # full form in pilot campaign
        dupes = {**base, 'package_tier': 'full', 'group_labels': ['A', 'A']}
        self.assertEqual(admin.post('/api/campaigns/', dupes, format='json').status_code, 400)

    def test_cannot_weaken_campaign_after_submissions(self):
        c = self.campaign([self.epa])
        self.submit(self.epa, c, 'A')
        admin = self.client_for(self.admin)
        self.assertEqual(admin.patch(f'/api/campaigns/{c.id}/', {'min_group_size': 2}, format='json').status_code, 400)
        self.assertEqual(admin.patch(f'/api/campaigns/{c.id}/', {'group_labels': ['B', 'C']}, format='json').status_code, 400)
        self.assertEqual(admin.patch(f'/api/campaigns/{c.id}/', {'min_group_size': 8}, format='json').status_code, 200)
        self.assertEqual(admin.delete(f'/api/campaigns/{c.id}/').status_code, 400)  # protected by its submissions

    def test_bulk_key_issuance(self):
        c = self.campaign([self.epa])
        admin = self.client_for(self.admin)
        res = admin.post(f'/api/campaigns/{c.id}/access-keys/',
                         {'form': self.epa.id, 'count': 3, 'group_label': 'A', 'expires_in_days': 7}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(len(res.json()['keys']), 3)
        keys = AccessKey.objects.filter(campaign=c)
        self.assertEqual(keys.count(), 3)
        self.assertTrue(all(not k.is_single_use and k.group_label == 'A' and k.form_id == self.epa.id and k.expires_at
                            and k.has_sub_access and not k.has_pilot_access for k in keys))
        listing = admin.get(f'/api/campaigns/{c.id}/access-keys/').json()
        self.assertEqual({k['used'] for k in listing}, {False})
        self.assertNotIn('used_at', listing[0])
        # validation
        bad_group = admin.post(f'/api/campaigns/{c.id}/access-keys/', {'form': self.epa.id, 'count': 1, 'group_label': 'Z'}, format='json')
        bad_form = admin.post(f'/api/campaigns/{c.id}/access-keys/', {'form': self.wdai_full.id, 'count': 1}, format='json')
        too_many = admin.post(f'/api/campaigns/{c.id}/access-keys/', {'form': self.epa.id, 'count': 501}, format='json')
        self.assertEqual([bad_group.status_code, bad_form.status_code, too_many.status_code], [400, 400, 400])
        self.assertEqual(self.client_for(self.staff).post(
            f'/api/campaigns/{c.id}/access-keys/', {'form': self.epa.id, 'count': 1}, format='json').status_code, 403)

    def test_csv_export_is_anonymised_and_respects_suppression(self):
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 2)
        self.submit_many(self.epa, c, 'B', 6)
        res = self.client_for(self.staff).get(f'/api/campaigns/{c.id}/export/?form={self.epa.id}')
        self.assertEqual(res.status_code, 200)
        lines = res.content.decode().strip().splitlines()
        header = lines[0].split(',')
        self.assertEqual(header[:2], ['group', 'submitted_month'])
        self.assertFalse({'id', 'submission_id', 'key', 'user', 'email', 'ip'} & set(header))
        self.assertEqual(len(lines) - 1, 8)
        groups = [l.split(',')[0] for l in lines[1:]]
        # A (2) is below the minimum and B (6) is complementary-hidden to keep the pool >= 5: both pooled
        self.assertEqual(set(groups), {'SUPPRESSED'})

    def test_csv_export_refused_when_total_too_small(self):
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 3)
        res = self.client_for(self.admin).get(f'/api/campaigns/{c.id}/export/?form={self.epa.id}')
        self.assertEqual(res.status_code, 409)

    def test_csv_export_neutralises_formula_injection(self):
        from .exports import _safe
        self.assertEqual(_safe('=HYPERLINK("x")'), "'=HYPERLINK(\"x\")")
        self.assertEqual(_safe('Ops'), 'Ops')

    def test_cross_tier_comparison(self):
        pilot = self.campaign([self.wdai_pilot], tier='pilot')
        full = self.campaign([self.wdai_full], tier='full')
        self.submit_many(self.wdai_pilot, pilot, 'A', 6, default=4)
        self.submit_many(self.wdai_full, full, 'A', 6, default=2)
        res = self.client_for(self.staff).get(
            f'/api/campaigns/{pilot.id}/compare/?with={full.id}&instrument=WDAI')
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(data['scoring_status'], 'provisional')
        self.assertTrue(any('Versions differ' in c and 'v1.1' in c and 'v2.1' in c for c in data['caveats']))
        self.assertTrue(any('Reference periods differ' in c for c in data['caveats']))
        self.assertEqual(len(data['items']), 6)
        row = next(i for i in data['items'] if i['pilot_item_code'] == 'WDAI-P-01')
        self.assertEqual(row['construct_key'], 'WDAI-F-02')
        self.assertFalse(row['wording_identical'])
        self.assertEqual(row['mean_difference'], 2.0)   # pilot risk 4 vs full risk 2
        dim = next(d for d in data['dimensions'] if d['dimension'] == 'time_pressure')
        self.assertEqual((dim['items_in_pilot'], dim['items_in_full']), (1, 3))
        # same-tier comparison is rejected
        other_full = self.campaign([self.wdai_full], tier='full')
        self.assertEqual(self.client_for(self.staff).get(
            f'/api/campaigns/{full.id}/compare/?with={other_full.id}&instrument=WDAI').status_code, 400)

    def test_organisation_results_endpoint(self):
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 6)
        res = self.client_for(self.staff).get(f'/api/organisations/{self.org.id}/results/?form={self.epa.id}')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['total']['n_submissions'], 6)
        self.assertEqual(self.client_for(self.staff).get(
            f'/api/organisations/{self.org.id}/results/?form={self.cpda.id}').status_code, 403)


# ---- legacy behaviour, admin and key validation ---------------------------------------------------
from django.contrib import admin as django_admin
from django.test import RequestFactory

from .admin import AccessKeyInline, AssessmentCampaignAdmin, QuestionInline, SubmissionAdmin


class LegacyFormsStillWorkTests(ReportingTestBase):
    """Non-EFIOVA forms, keys and submissions behave exactly as before."""

    def make_legacy_form(self):
        form = Form.objects.create(title='Legacy PLI', form_type='assessment', code='PLI', type='pilot', order=1,
                                   min_score=0, max_score=8, created_by=self.admin)
        for i in (1, 2):
            q = Question.objects.create(form=form, question_text=f'Q{i}', question_type='likert', required=True,
                                        order=i, min_value=1, max_value=5)
            for v in range(1, 6):
                QuestionOption.objects.create(question=q, value=f'{v} - label', score=v)
        return form

    def test_legacy_submit_and_scoring(self):
        form = self.make_legacy_form()
        questions = list(form.questions.all())
        payload = {'answers': [{'question': q.id, 'answer_text': '4 - label'} for q in questions]}
        res = APIClient().post(f'/api/forms/{form.id}/submit/', payload, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertEqual(body['score_result']['raw_score'], 8)
        sub = Submission.objects.get(pk=body['submission']['id'])
        self.assertIsNone(sub.campaign_id)
        self.assertEqual(sub.answers.count(), 2)
        self.assertIsNone(sub.answers.first().numeric_value)

    def test_legacy_access_key_flow(self):
        form = self.make_legacy_form()
        key = AccessKey.objects.create(company_name='Legacy Co', has_pilot_access=True)
        client = APIClient()
        valid = client.post('/api/forms/validate_key/', {'access_key': str(key.key)}, format='json').json()
        self.assertTrue(valid['valid'])
        listing = client.get('/api/forms/by_type/?type=pilot', HTTP_X_ACCESS_KEY=str(key.key)).json()
        self.assertIn(form.id, [f['id'] for f in listing['forms']])
        self.assertEqual(client.get('/api/forms/by_type/?type=pilot').json()['forms'], [])  # no key, no forms

    def test_legacy_submit_endpoint_refuses_efiova_forms(self):
        res = APIClient().post(f'/api/forms/{self.epa.id}/submit/', {'answers': []}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(Submission.objects.count(), 0)

    def test_legacy_question_edit_unaffected_but_efiova_edit_blocked_after_submission(self):
        legacy = self.make_legacy_form()
        Submission.objects.create(form=legacy)
        admin = APIClient()
        admin.force_authenticate(self.admin)
        q = legacy.questions.first()
        self.assertEqual(admin.patch(f'/api/questions/{q.id}/', {'question_text': 'edited'}, format='json').status_code, 200)

        c = self.campaign([self.epa])
        self.submit(self.epa, c, 'A')
        eq = self.epa.questions.first()
        res = admin.patch(f'/api/questions/{eq.id}/', {'question_text': 'edited'}, format='json')
        self.assertEqual(res.status_code, 409)
        eq.refresh_from_db()
        self.assertNotEqual(eq.question_text, 'edited')
        # FormViewSet only finds forms the X-ACCESS-KEY header grants, even for admins (existing behaviour)
        key = AccessKey.objects.create(has_sub_access=True)
        res = admin.patch(f'/api/forms/{self.epa.id}/', {'version': '9.9'}, format='json', HTTP_X_ACCESS_KEY=str(key.key))
        self.assertEqual(res.status_code, 409)
        self.epa.refresh_from_db()
        self.assertEqual(self.epa.version, '2.1')


class CampaignKeyValidationTests(ReportingTestBase):
    def test_key_must_match_campaign_form_and_labels(self):
        c = self.campaign([self.epa], labels=('A',))
        AccessKey(campaign=c, form=self.epa, group_label='A').full_clean()
        for kwargs in ({'form': self.wdai_full}, {'form': self.epa, 'group_label': 'Z'}):
            with self.assertRaises(Exception):
                AccessKey(campaign=c, **{'group_label': '', **kwargs}).full_clean()

    def test_legacy_key_validation_unchanged(self):
        AccessKey(company_name='Acme').full_clean()


class AdminTests(ReportingTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.superuser = User.objects.create_superuser('root@example.com', 'pw', name='Root')

    def setUp(self):
        self.client.force_login(self.superuser)

    def request(self):
        request = RequestFactory().get('/')
        request.user = self.superuser
        return request

    def test_admin_pages_render(self):
        c = self.campaign([self.epa])
        self.submit(self.epa, c, 'A')
        urls = [
            '/admin/forms/form/', f'/admin/forms/form/{self.epa.id}/change/',
            f'/admin/forms/form/{self.wdai_pilot.id}/change/',
            '/admin/forms/organisation/', '/admin/forms/assessmentcampaign/',
            '/admin/forms/assessmentcampaign/add/', f'/admin/forms/assessmentcampaign/{c.id}/change/',
            '/admin/forms/submission/', '/admin/forms/accesskey/',
            f'/admin/forms/question/{self.epa.questions.first().id}/change/',
        ]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_campaign_page_shows_counts_but_no_key_timestamps(self):
        c = self.campaign([self.epa])
        self.submit_many(self.epa, c, 'A', 3)
        self.submit_many(self.epa, c, 'B', 2)
        key = AccessKey.objects.create(campaign=c, form=self.epa, is_single_use=True, used_at=timezone.now())
        html = self.client.get(f'/admin/forms/assessmentcampaign/{c.id}/change/').content.decode()
        self.assertIn('EPA v2.1 / A: 3', html)
        self.assertIn('EPA v2.1 / B: 2', html)
        self.assertNotIn(key.used_at.strftime('%H:%M:%S'), html)
        key_html = self.client.get(f'/admin/forms/accesskey/{key.id}/change/').content.decode()
        self.assertNotIn('used_at', key_html)

    def test_locked_form_is_read_only_in_admin(self):
        request = self.request()
        form_admin = django_admin.site._registry[Form]
        question_inline = QuestionInline(Form, django_admin.site)
        self.assertTrue(question_inline.has_add_permission(request, self.epa))
        c = self.campaign([self.epa])
        self.submit(self.epa, c, 'A')
        self.assertFalse(question_inline.has_add_permission(request, self.epa))
        self.assertFalse(question_inline.has_change_permission(request, self.epa))
        self.assertFalse(question_inline.has_delete_permission(request, self.epa))
        self.assertFalse(form_admin.has_delete_permission(request, self.epa))
        self.assertIn('version', form_admin.get_readonly_fields(request, self.epa))
        self.assertNotIn('version', form_admin.get_readonly_fields(request, self.wdai_pilot))

    def test_efiova_submissions_cannot_be_changed_or_deleted_in_admin(self):
        c = self.campaign([self.epa])
        sub = self.submit(self.epa, c, 'A')
        legacy = Submission.objects.create(form=Form.objects.create(title='L', form_type='survey', created_by=self.admin))
        sub_admin = SubmissionAdmin(Submission, django_admin.site)
        request = self.request()
        self.assertFalse(sub_admin.has_change_permission(request, sub))
        self.assertFalse(sub_admin.has_delete_permission(request, sub))
        self.assertTrue(sub_admin.has_delete_permission(request, legacy))
        sub_admin.message_user = lambda *a, **k: None
        sub_admin.delete_queryset(request, Submission.objects.all())
        self.assertTrue(Submission.objects.filter(pk=sub.pk).exists())
        self.assertFalse(Submission.objects.filter(pk=legacy.pk).exists())

    def test_inline_key_issuance(self):
        c = self.campaign([self.epa], labels=('A',))
        campaign_admin = AssessmentCampaignAdmin(AssessmentCampaign, django_admin.site)
        inline = AccessKeyInline(AssessmentCampaign, django_admin.site)
        request = self.request()
        self.assertFalse(inline.has_add_permission(request, None))   # campaign must be saved first
        self.assertTrue(inline.has_add_permission(request, c))
        self.assertFalse(inline.has_delete_permission(request, c))

        class FakeFormset:
            model = AccessKey
            def save(self, commit=True):
                return [AccessKey(form=self_form, group_label='A')]
            def save_m2m(self):
                pass
        self_form = self.epa
        class FakeForm:
            instance = c
        campaign_admin.save_formset(request, FakeForm(), FakeFormset(), change=True)
        key = AccessKey.objects.get(campaign=c)
        self.assertTrue(key.is_single_use)
        self.assertTrue(key.has_sub_access and not key.has_pilot_access)
        self.assertEqual(key.company_name, 'Acme')

    def test_campaign_admin_form_rejects_tier_mismatch_and_weakening(self):
        from .admin import CampaignAdminForm
        data = {'organisation': self.org.id, 'name': 'X', 'package_tier': 'pilot', 'forms': [self.epa.id],
                'status': 'draft', 'min_group_size': 5, 'group_labels': '[]'}
        form = CampaignAdminForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertIn('forms', form.errors)

        c = self.campaign([self.epa])
        self.submit(self.epa, c, 'A')
        data = {'organisation': self.org.id, 'name': c.name, 'package_tier': 'full', 'forms': [self.epa.id],
                'status': 'active', 'min_group_size': 2, 'group_labels': '["A", "B", "C"]'}
        form = CampaignAdminForm(data=data, instance=c)
        self.assertFalse(form.is_valid())
        self.assertIn('min_group_size', form.errors)


class UserDeletionTests(ReportingTestBase):
    def test_deleting_creator_keeps_forms_questions_and_submissions(self):
        creator = User.objects.create_user('creator@sereniqhq.com', 'pw', name='Creator', role='admin')
        legacy = Form.objects.create(title='Legacy', form_type='survey', created_by=creator)
        Question.objects.create(form=legacy, question_text='Q', question_type='text')
        Form.objects.filter(pk=self.epa.pk).update(created_by=creator)
        c = self.campaign([self.epa])
        self.submit(self.epa, c, 'A')
        counts = (Form.objects.count(), Question.objects.count(), QuestionOption.objects.count(),
                  Submission.objects.count(), Answer.objects.count())

        creator.delete()

        self.assertEqual(counts, (Form.objects.count(), Question.objects.count(), QuestionOption.objects.count(),
                                  Submission.objects.count(), Answer.objects.count()))
        self.assertIsNone(Form.objects.get(pk=legacy.pk).created_by)
        self.assertIsNone(Form.objects.get(pk=self.epa.pk).created_by)


class KeyFormAssignmentTests(EfiovaModelTestBase):
    """Access keys open a custom set of forms; form_group bundles forms by who answers them."""

    def setUp(self):
        self.epa, _ = self.make_form('EPA', order=101)
        self.cri, _ = self.make_form('CRI', order=102)
        self.eill, _ = self.make_form('EILL', order=103)
        Form.objects.filter(pk=self.epa.pk).update(form_group='employees')
        Form.objects.filter(pk=self.cri.pk).update(form_group='visibility_staff')
        Form.objects.filter(pk=self.eill.pk).update(form_group='executives')
        self.client.defaults['HTTP_HOST'] = 'localhost'

    def ids(self, response):
        data = response.json()
        data = data.get('results', data) if isinstance(data, dict) else data
        return {f['id'] for f in data}

    def test_key_with_assigned_forms_sees_only_those(self):
        key = AccessKey.objects.create(company_name='Acme', has_pilot_access=False, has_sub_access=False)
        key.forms.set([self.epa, self.eill])
        r = self.client.get('/api/forms/', HTTP_X_ACCESS_KEY=str(key.key))
        self.assertEqual(self.ids(r), {self.epa.pk, self.eill.pk})
        self.assertEqual(self.client.get(f'/api/forms/{self.cri.pk}/', HTTP_X_ACCESS_KEY=str(key.key)).status_code, 404)

    def test_assigned_forms_override_tier_flags(self):
        # a sub form is reachable even on a pilot-only key once it is assigned
        key = AccessKey.objects.create(has_pilot_access=True, has_sub_access=False)
        key.forms.set([self.cri])
        self.assertEqual(self.ids(self.client.get('/api/forms/', HTTP_X_ACCESS_KEY=str(key.key))), {self.cri.pk})

    def test_key_without_forms_keeps_tier_behaviour(self):
        key = AccessKey.objects.create(has_pilot_access=True, has_sub_access=True)
        r = self.client.get('/api/forms/', HTTP_X_ACCESS_KEY=str(key.key))
        self.assertEqual(self.ids(r), {self.epa.pk, self.cri.pk, self.eill.pk})

    def test_no_key_sees_nothing(self):
        self.assertEqual(self.ids(self.client.get('/api/forms/')), set())

    def test_form_group_filter(self):
        key = AccessKey.objects.create()
        key.forms.set([self.epa, self.cri, self.eill])
        r = self.client.get('/api/forms/?form_group=executives', HTTP_X_ACCESS_KEY=str(key.key))
        self.assertEqual(self.ids(r), {self.eill.pk})

    def test_validate_key_lists_forms(self):
        key = AccessKey.objects.create()
        key.forms.set([self.epa])
        r = self.client.post('/api/forms/validate_key/', {'access_key': str(key.key)}, content_type='application/json')
        self.assertEqual([f['id'] for f in r.json()['forms']], [self.epa.pk])
        self.assertEqual(r.json()['forms'][0]['form_group'], 'employees')

    def test_inactive_or_expired_key_sees_nothing(self):
        key = AccessKey.objects.create(is_active=False)
        key.forms.set([self.epa])
        self.assertEqual(self.ids(self.client.get('/api/forms/', HTTP_X_ACCESS_KEY=str(key.key))), set())

    def test_admin_generates_key_for_forms_and_groups(self):
        self.client.force_login(self.user)
        r = self.client.post('/api/access-keys/generate/', {
            'company_name': 'Acme', 'form_ids': [self.epa.pk], 'form_groups': ['executives'],
        }, content_type='application/json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(set(r.json()['forms']), {self.epa.pk, self.eill.pk})

    def test_generate_rejects_unknown_form_or_group(self):
        self.client.force_login(self.user)
        for body in ({'form_ids': [99999]}, {'form_groups': ['nonsense']}):
            r = self.client.post('/api/access-keys/generate/', {'company_name': 'A', **body}, content_type='application/json')
            self.assertEqual(r.status_code, 400)
        self.assertEqual(AccessKey.objects.count(), 0)

    def test_assign_forms_replaces_and_clears(self):
        self.client.force_login(self.user)
        key = AccessKey.objects.create(company_name='Acme')
        url = f'/api/admin/access-keys/{key.pk}/assign_forms/'
        self.client.patch(url, {'form_ids': [self.epa.pk, self.cri.pk]}, content_type='application/json')
        self.assertEqual(set(key.forms.values_list('pk', flat=True)), {self.epa.pk, self.cri.pk})
        self.client.patch(url, {'form_ids': []}, content_type='application/json')
        self.assertFalse(key.forms.exists())

    def test_form_group_change_allowed_on_locked_form(self):
        form, q = self.make_form('WDAI', order=110)
        Submission.objects.create(form=form)
        self.assertTrue(form.is_locked)
        form.form_group = 'employees'
        form.save()  # not frozen wording


class SeedFormGroupTests(TestCase):
    def test_seed_sets_groups_and_acronym_titles(self):
        from django.core.management import call_command
        User.objects.create_user('a@example.com', 'pw', name='A', role='admin')
        call_command('seed_efiova', verbosity=0)
        groups = {f.instrument_code: f.form_group for f in Form.objects.exclude(instrument_code='').exclude(instrument_code__startswith='EILL-LAB')}
        self.assertEqual(groups, {'EPA': 'employees', 'WDAI': 'employees', 'OCEI': 'employees', 'CRI': 'visibility_staff',
                                  'CPDA': 'process_owners', 'EILL': 'executives', 'ESS': 'invited_employees'})
        self.assertIn('(OCP)', Form.objects.get(instrument_code='EPA', type='sub').title)
        self.assertEqual(Form.objects.exclude(form_group='').count(), 16)


class RespondentApiTests(EfiovaModelTestBase):
    """Public key-based API: GET /api/assessments/<key>/ and POST .../forms/<id>/submit/."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # throttle counters
        self.client.defaults['HTTP_HOST'] = 'localhost'
        self.form, self.q1 = self.make_form('EPA', order=101)
        self.q1.required = True
        self.q1.question_type = 'likert'
        self.q1.save()
        self.q1.options.all().delete()
        self.opts = {n: QuestionOption.objects.create(question=self.q1, value=str(n), numeric_value=n, score=n) for n in range(1, 6)}
        self.na = QuestionOption.objects.create(question=self.q1, value='Not enough visibility', is_not_applicable=True)
        self.q2 = Question.objects.create(form=self.form, question_text='Why?', question_type='long_text', required=False, order=2)
        self.key = AccessKey.objects.create(company_name='Acme')
        self.key.forms.set([self.form])
        self.base = f'/api/assessments/{self.key.key}/'
        self.submit_url = f'{self.base}forms/{self.form.pk}/submit/'

    def post(self, body, url=None):
        return self.client.post(url or self.submit_url, body, content_type='application/json')

    def test_get_returns_forms_without_scoring_metadata(self):
        r = self.client.get(self.base)
        self.assertEqual(r.status_code, 200)
        form = r.json()['forms'][0]
        self.assertEqual(form['id'], self.form.pk)
        q = form['questions'][0]
        self.assertEqual(len(q['options']), 6)
        for hidden in ('polarity', 'dimension', 'construct_key', 'item_code'):
            self.assertNotIn(hidden, q)
        self.assertNotIn('score', q['options'][0])

    def test_only_assigned_forms_and_bad_keys(self):
        other, _ = self.make_form('CRI', order=102)
        self.assertEqual(self.client.get(f'{self.base}forms/{other.pk}/').status_code, 404)
        for bad in ('not-a-uuid', str(uuid.uuid4())):
            self.assertEqual(self.client.get(f'/api/assessments/{bad}/').status_code, 403)
        self.key.is_active = False
        self.key.save()
        self.assertEqual(self.client.get(self.base).status_code, 403)

    def test_submit_by_option_numeric_and_na(self):
        body = {'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'option': self.opts[4].pk}]}
        self.assertEqual(self.post(body).status_code, 201)
        body['answers'] = [{'question': self.q1.pk, 'numeric_value': 2}]
        self.assertEqual(self.post(body).status_code, 201)
        body['answers'] = [{'question': self.q1.pk, 'is_not_applicable': True}]
        self.assertEqual(self.post(body).status_code, 201)
        got = list(Answer.objects.order_by('id').values_list('numeric_value', 'is_not_applicable'))
        self.assertEqual(got, [(4, False), (2, False), (None, True)])

    def test_submission_stores_no_identity(self):
        self.client.force_login(self.user)  # even a logged-in admin must not be attached
        r = self.post({'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'numeric_value': 3}]})
        self.assertEqual(r.status_code, 201)
        sub = Submission.objects.get()
        self.assertIsNone(sub.submitted_by)
        self.assertEqual(sub.submitted_at.hour, 0)
        self.assertNotIn('id', r.json())

    def test_validation_errors_write_nothing(self):
        cases = [
            {'consent_acknowledged': False, 'answers': [{'question': self.q1.pk, 'numeric_value': 3}]},   # no consent
            {'consent_acknowledged': True, 'answers': []},                                               # required missing
            {'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'numeric_value': 3}] * 2},  # duplicate
            {'consent_acknowledged': True, 'answers': [{'question': 99999, 'numeric_value': 3}]},        # unknown question
            {'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'option': 99999}]},      # foreign option
            {'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'numeric_value': 9}]},   # out of range
            {'consent_acknowledged': True, 'process_name': 'x', 'answers': [{'question': self.q1.pk, 'numeric_value': 3}]},
        ]
        for body in cases:
            self.assertEqual(self.post(body).status_code, 400, body)
        self.assertEqual(Submission.objects.count(), 0)
        self.assertEqual(Answer.objects.count(), 0)

    def test_free_text_stored_and_optional(self):
        base = {'consent_acknowledged': True}
        r = self.post({**base, 'answers': [{'question': self.q1.pk, 'numeric_value': 3},
                                           {'question': self.q2.pk, 'answer_text': '  my reasoning  '}]})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(Answer.objects.get(question=self.q2).answer_text, 'my reasoning')
        r = self.post({**base, 'answers': [{'question': self.q1.pk, 'numeric_value': 3}, {'question': self.q2.pk, 'answer_text': '   '}]})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(Answer.objects.filter(question=self.q2).count(), 1)  # blank text not stored

    def test_required_free_text(self):
        Question.objects.filter(pk=self.q2.pk).update(required=True)
        r = self.post({'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'numeric_value': 3}]})
        self.assertEqual(r.status_code, 400)

    def test_submitting_locks_the_form(self):
        self.post({'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'numeric_value': 3}]})
        self.assertTrue(Form.objects.get(pk=self.form.pk).is_locked)

    def test_campaign_single_use_key(self):
        org = Organisation.objects.create(name='Acme')
        campaign = AssessmentCampaign.objects.create(
            organisation=org, name='C', package_tier='full', status='active', group_labels=['Ops'], created_by=self.user)
        campaign.forms.add(self.form)
        key = AccessKey.objects.create(campaign=campaign, form=self.form, group_label='Ops', is_single_use=True)
        url = f'/api/assessments/{key.key}/forms/{self.form.pk}/submit/'
        body = {'consent_acknowledged': True, 'group_label': 'IGNORED',
                'answers': [{'question': self.q1.pk, 'numeric_value': 3}]}
        self.assertEqual(self.post(body, url).status_code, 201)
        sub = Submission.objects.get()
        self.assertEqual((sub.campaign_id, sub.group_label), (campaign.pk, 'Ops'))  # label comes from the key
        key.refresh_from_db()
        self.assertIsNotNone(key.used_at)
        self.assertEqual(key.used_at.hour, 0)
        self.assertEqual(self.post(body, url).status_code, 403)  # used
        self.assertEqual(Submission.objects.count(), 1)

    def test_closed_campaign_key_is_refused(self):
        org = Organisation.objects.create(name='Acme')
        campaign = AssessmentCampaign.objects.create(organisation=org, name='C', package_tier='full', status='closed', created_by=self.user)
        campaign.forms.add(self.form)
        key = AccessKey.objects.create(campaign=campaign, form=self.form, is_single_use=True)
        r = self.client.get(f'/api/assessments/{key.key}/')
        self.assertEqual(r.json()['forms'], [])
        self.assertEqual(self.post({'consent_acknowledged': True, 'answers': []}, f'/api/assessments/{key.key}/forms/{self.form.pk}/submit/').status_code, 404)

    def test_throttle(self):
        from rest_framework.throttling import SimpleRateThrottle
        SimpleRateThrottle.THROTTLE_RATES = {**SimpleRateThrottle.THROTTLE_RATES, 'assessment_submit': '2/hour'}
        try:
            codes = [self.post({'consent_acknowledged': False, 'answers': []}).status_code for _ in range(3)]
        finally:
            SimpleRateThrottle.THROTTLE_RATES = {**SimpleRateThrottle.THROTTLE_RATES, 'assessment_submit': '20/hour'}
        self.assertEqual(codes, [400, 400, 429])


class ScenarioLabTests(TestCase):
    def setUp(self):
        from django.core.management import call_command
        User.objects.create_user('a@example.com', 'pw', name='A', role='admin')
        call_command('seed_efiova', verbosity=0)

    def test_labs_seeded(self):
        labs = Form.objects.filter(instrument_code__startswith='EILL-LAB')
        self.assertEqual(sorted(f.instrument_code for f in labs), ['EILL-LAB-A', 'EILL-LAB-B'])
        for lab in labs:
            self.assertEqual((lab.form_group, lab.scale_type, lab.type, lab.is_attributable), ('executives', 'open_text', 'sub', True))
            qs = list(lab.questions.order_by('order'))
            self.assertEqual(len(qs), 7)
            self.assertTrue(all(q.question_type == 'long_text' and not q.options.exists() for q in qs))
            self.assertEqual([q.required for q in qs], [True] * 6 + [False])
        self.assertIn('Capacity Collision', Form.objects.get(instrument_code='EILL-LAB-A').title)

    def test_lab_submission_roundtrip_and_no_aggregation(self):
        lab = Form.objects.get(instrument_code='EILL-LAB-A')
        key = AccessKey.objects.create(company_name='Execs')
        key.forms.set([lab])
        answers = [{'question': q.pk, 'answer_text': f'answer {q.order}'} for q in lab.questions.all() if q.required]
        r = self.client.post(f'/api/assessments/{key.key}/forms/{lab.pk}/submit/',
                             {'consent_acknowledged': True, 'answers': answers}, content_type='application/json',
                             HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Answer.objects.filter(submission__form=lab).count(), 6)

    def test_seed_is_idempotent(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command('seed_efiova', stdout=out)
        self.assertIn('0 created, 0 updated, 16 unchanged', out.getvalue())


class SubmissionAdminAnswersTests(EfiovaModelTestBase):
    def test_submission_page_lists_all_answers_in_order(self):
        form, q1 = self.make_form('EPA', order=101)
        q2 = Question.objects.create(form=form, question_text='Why? <b>x</b>', question_type='long_text', item_number=2, order=2)
        sub = Submission.objects.create(form=form)
        Answer.objects.create(submission=sub, question=q2, answer_text='line one\nline two')
        Answer.objects.create(submission=sub, question=q1, answer_text='Agree', numeric_value=4)
        admin_user = User.objects.create_superuser('root@example.com', 'pw', name='Root')
        self.client.force_login(admin_user)
        r = self.client.get(f'/admin/forms/submission/{sub.pk}/change/', HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertLess(html.index('Q1'), html.index('Why?'))       # question order, not insertion order
        self.assertIn('line one\nline two', html)
        self.assertIn('Why? &lt;b&gt;x&lt;/b&gt;', html)             # escaped
        self.assertNotIn('add-row', html)                            # read-only inline: no add button
        listing = self.client.get('/admin/forms/submission/', HTTP_HOST='localhost')
        self.assertEqual(listing.status_code, 200)


class KeyAttributionTests(RespondentApiTests):
    """Submissions record which key they came from, except a single-use key on an anonymous form."""

    def body(self):
        return {'consent_acknowledged': True, 'answers': [{'question': self.q1.pk, 'numeric_value': 3}]}

    def test_shared_key_is_linked_even_on_anonymous_form(self):
        self.assertEqual(self.post(self.body()).status_code, 201)
        self.assertEqual(Submission.objects.get().access_key_id, self.key.pk)

    def test_single_use_key_not_linked_on_anonymous_form(self):
        org = Organisation.objects.create(name='Acme')
        campaign = AssessmentCampaign.objects.create(
            organisation=org, name='C', package_tier='full', status='active', group_labels=['Ops'], created_by=self.user)
        campaign.forms.add(self.form)
        key = AccessKey.objects.create(campaign=campaign, form=self.form, group_label='Ops', is_single_use=True)
        r = self.post(self.body(), f'/api/assessments/{key.key}/forms/{self.form.pk}/submit/')
        self.assertEqual(r.status_code, 201)
        sub = Submission.objects.get()
        self.assertIsNone(sub.access_key)                                   # not linked to the person's key
        self.assertEqual((sub.campaign_id, sub.group_label), (campaign.pk, 'Ops'))  # but campaign + group are known

    def test_single_use_key_is_linked_on_attributable_form(self):
        Form.objects.filter(pk=self.form.pk).update(is_attributable=True)
        org = Organisation.objects.create(name='Acme')
        campaign = AssessmentCampaign.objects.create(
            organisation=org, name='C', package_tier='full', status='active', created_by=self.user)
        campaign.forms.add(self.form)
        key = AccessKey.objects.create(campaign=campaign, form=self.form, is_single_use=True)
        self.post(self.body(), f'/api/assessments/{key.key}/forms/{self.form.pk}/submit/')
        self.assertEqual(Submission.objects.get().access_key_id, key.pk)

    def test_key_is_never_exposed_by_public_apis_and_survives_no_delete(self):
        self.post(self.body())
        self.assertNotIn('access_key', self.client.get('/api/submissions/', HTTP_HOST='localhost').content.decode())
        self.key.delete()
        self.assertIsNone(Submission.objects.get().access_key)  # deleting a key never deletes responses


class SubmissionKeyAdminFilterTests(TestCase):
    def test_filter_search_and_link_by_access_key(self):
        user = User.objects.create_user('a@example.com', 'pw', name='A', role='admin')
        form = Form.objects.create(title='F', form_type='assessment', type='sub', instrument_code='EPA', version='2.1',
                                   scale_type='agreement', created_by=user)
        k1 = AccessKey.objects.create(company_name='Alpha Group')
        k2 = AccessKey.objects.create(company_name='Beta Group')
        AccessKey.objects.create(company_name='Unused Group')
        s1 = Submission.objects.create(form=form, access_key=k1)
        Submission.objects.create(form=form, access_key=k2)
        root = User.objects.create_superuser('root@example.com', 'pw', name='Root')
        self.client.force_login(root)
        get = lambda q='': self.client.get('/admin/forms/submission/' + q, HTTP_HOST='localhost')

        by_filter = get(f'?access_key__id__exact={k1.pk}')
        self.assertEqual([o.pk for o in by_filter.context['cl'].result_list], [s1.pk])
        for term in ('Alpha', str(k1.key), str(k1.key)[:8]):
            self.assertEqual([o.pk for o in get(f'?q={term}').context['cl'].result_list], [s1.pk], term)
        self.assertEqual([o.pk for o in get('?access_key__id__exact=none').context['cl'].result_list], [])
        self.assertEqual(get('?access_key__id__exact=any').context['cl'].result_list.count(), 2)
        sidebar = get().content.decode()
        self.assertIn('Alpha Group', sidebar)
        self.assertNotIn('Unused Group', sidebar)   # filter lists only keys that have submissions

        keys_page = self.client.get('/admin/forms/accesskey/', HTTP_HOST='localhost').content.decode()
        self.assertIn(f'?access_key__id__exact={k1.pk}', keys_page)


class IntendedForTests(TestCase):
    """intended_for lists the departments from the guide's cross-reference table, with their conditions."""

    PLAIN = ['Operations', 'Finance and Accounting', 'Marketing and Communications', 'Sales and Business Development',
             'IT and Technology']

    def setUp(self):
        from django.core.management import call_command
        User.objects.create_user('a@example.com', 'pw', name='A', role='admin')
        call_command('seed_efiova', verbosity=0)

    def form(self, code, type_='pilot'):
        return Form.objects.get(instrument_code=code, type=type_)

    def test_only_the_ten_departments_exist(self):
        from .models import Role
        self.assertEqual(list(Role.objects.values_list('name', flat=True)),
                         ['HR'] + self.PLAIN + ['Legal and Compliance', 'Customer Service', 'Administration',
                                                'Procurement and Supply'])

    def test_each_instrument_matches_the_table(self):
        epa = ['HR'] + self.PLAIN + ['Legal and Compliance', 'Customer Service', 'Administration', 'Procurement and Supply']
        eill = [f'{d} (exec only)' for d in ['HR'] + self.PLAIN + ['Legal and Compliance']]
        for type_ in ('pilot', 'sub'):
            self.assertEqual(self.form('EPA', type_).intended_for_labels, epa)
            self.assertEqual(self.form('EILL', type_).intended_for_labels, eill)
            self.assertEqual(self.form('WDAI', type_).intended_for_labels,
                             ['HR (process-linked)'] + self.PLAIN + [
                                 'Legal and Compliance (only if process-linked)', 'Customer Service',
                                 'Administration (only if process-linked)', 'Procurement and Supply'])
        self.assertIn('Procurement and Supply (via "other functions")', self.form('CRI').intended_for_labels)
        self.assertIn('HR (owners)', self.form('CPDA').intended_for_labels)
        self.assertIn('HR (selected)', self.form('ESS').intended_for_labels)
        for lab in ('EILL-LAB-A', 'EILL-LAB-B'):
            self.assertEqual(Form.objects.get(instrument_code=lab).intended_for_labels, eill)

    def test_apis_return_the_list(self):
        key = AccessKey.objects.create(company_name='x')
        key.forms.set([self.form('EILL')])
        expected = self.form('EILL').intended_for_labels
        one = self.client.get(f'/api/assessments/{key.key}/', HTTP_HOST='localhost').json()['forms'][0]
        self.assertEqual(one['intended_for'], expected)
        listed = self.client.get('/api/forms/', HTTP_X_ACCESS_KEY=str(key.key), HTTP_HOST='localhost').json()
        self.assertEqual(listed.get('results', listed)[0]['intended_for'], expected)

    def test_seed_never_overwrites_what_was_chosen_in_the_admin(self):
        from django.core.management import call_command
        form = self.form('EPA')
        Submission.objects.create(form=form)
        form.audience.exclude(role__slug='hr').delete()
        call_command('seed_efiova', verbosity=0)
        self.assertEqual(form.intended_for_labels, ['HR'])

    def test_seed_rejects_bad_fixture_values(self):
        from .management.commands.seed_efiova import audience_problems
        hr = {'department': 'hr', 'condition': ''}
        self.assertEqual(audience_problems({'intended_for': [hr]}), [])
        self.assertTrue(audience_problems({'intended_for': []}))
        self.assertTrue(audience_problems({'intended_for': [hr, hr]}))
        self.assertTrue(audience_problems({'intended_for': [{'department': 'nope'}]}))

    def test_department_in_use_cannot_be_deleted(self):
        from django.core.exceptions import ValidationError
        from django.db.models import ProtectedError
        from .models import Role
        with self.assertRaises((ValidationError, ProtectedError)), transaction.atomic():
            Role.objects.get(slug='hr').delete()

    def test_admin_pages_render(self):
        root = User.objects.create_superuser('root@example.com', 'pw', name='Root')
        self.client.force_login(root)
        for url in (f'/admin/forms/form/{self.form("ESS").pk}/change/', '/admin/forms/form/', '/admin/forms/role/'):
            self.assertEqual(self.client.get(url, HTTP_HOST='localhost').status_code, 200, url)


class KeyDepartmentTests(TestCase):
    """One department per key: intended_for is narrowed to it, and forms that don't apply are refused or hidden."""

    def setUp(self):
        from django.core.management import call_command
        from .models import Role
        self.admin = User.objects.create_user('a@example.com', 'pw', name='A', role='admin')
        call_command('seed_efiova', verbosity=0)
        self.client.defaults['HTTP_HOST'] = 'localhost'
        self.hr = Role.objects.get(slug='hr')
        self.cs = Role.objects.get(slug='customer-service')
        self.wdai = Form.objects.get(instrument_code='WDAI', type='pilot')
        self.eill = Form.objects.get(instrument_code='EILL', type='pilot')

    def key(self, department, forms=(), **kwargs):
        key = AccessKey.objects.create(department=department, **kwargs)
        key.forms.set(forms)
        return key

    def listed(self, response):
        data = response.json()
        return data.get('results', data.get('forms', data)) if isinstance(data, dict) else data

    def test_every_endpoint_returns_only_the_keys_department(self):
        key = self.key(self.hr, [self.wdai])
        expected = ['HR (process-linked)']
        base = f'/api/assessments/{key.key}/'
        body = self.client.get(base).json()
        self.assertEqual((body['department'], body['forms'][0]['intended_for']), ('HR', expected))
        self.assertEqual(self.client.get(f'{base}forms/{self.wdai.pk}/').json()['intended_for'], expected)
        for url in ('/api/forms/', '/api/forms/by_type/?type=pilot'):
            self.assertEqual(self.listed(self.client.get(url, HTTP_X_ACCESS_KEY=str(key.key)))[0]['intended_for'], expected)
        one = self.client.get(f'/api/forms/{self.wdai.pk}/', HTTP_X_ACCESS_KEY=str(key.key)).json()
        self.assertEqual(one['intended_for'], expected)

    def test_company_name_is_on_every_form(self):
        key = self.key(self.hr, [self.wdai], company_name='Acme Ltd')
        base = f'/api/assessments/{key.key}/'
        header = {'HTTP_X_ACCESS_KEY': str(key.key)}
        seen = [self.client.get(base).json()['forms'][0], self.client.get(f'{base}forms/{self.wdai.pk}/').json(),
                self.listed(self.client.get('/api/forms/', **header))[0],
                self.client.get(f'/api/forms/{self.wdai.pk}/', **header).json(),
                self.client.get('/api/forms/by_type/?type=pilot', **header).json()['forms'][0]]
        self.assertEqual([f['company_name'] for f in seen], ['Acme Ltd'] * 5)

    def test_non_applicable_forms_are_hidden(self):
        key = self.key(self.cs, has_pilot_access=True, has_sub_access=True)
        codes = {f['instrument_code'] for f in self.client.get(f'/api/assessments/{key.key}/').json()['forms']}
        self.assertEqual(codes, {'EPA', 'WDAI', 'OCEI', 'CRI', 'CPDA', 'ESS'})
        assigned = self.key(self.cs, [self.eill])   # forced in behind validation
        self.assertEqual(self.client.get(f'/api/assessments/{assigned.key}/').json()['forms'], [])
        self.assertEqual(self.client.get(f'/api/assessments/{assigned.key}/forms/{self.eill.pk}/').status_code, 404)

    def test_key_without_department_is_unchanged(self):
        key = self.key(None, [self.wdai])
        body = self.client.get(f'/api/assessments/{key.key}/').json()
        self.assertIsNone(body['department'])
        self.assertEqual(len(body['forms'][0]['intended_for']), 10)

    def test_apis_create_and_reject(self):
        from rest_framework.test import APIClient
        api = APIClient(HTTP_HOST='localhost')
        api.force_authenticate(self.admin)
        for url in ('/api/admin/access-keys/generate_key/', '/api/access-keys/generate/'):
            good = api.post(url, {'company_name': 'x', 'department': 'hr', 'form_ids': [self.wdai.pk]}, format='json')
            self.assertEqual((good.status_code, good.json()['department']), (201, 'hr'), url)
            for data in ({'department': 'customer-service', 'form_ids': [self.eill.pk]}, {'department': 'nope'}):
                bad = api.post(url, {'company_name': 'x', **data}, format='json')
                self.assertEqual(bad.status_code, 400, (url, data))
        key = self.key(self.cs, [self.wdai])
        url = f'/api/admin/access-keys/{key.pk}/'
        self.assertEqual(api.patch(url + 'assign_forms/', {'form_ids': [self.eill.pk]}, format='json').status_code, 400)
        self.assertEqual(api.patch(url, {'forms': [self.eill.pk]}, format='json').status_code, 400)
        self.assertEqual(api.patch(url, {'department': 'hr', 'forms': [self.eill.pk]}, format='json').status_code, 200)

    def test_admin_rejects_mismatch_and_protects_department(self):
        from django.core.exceptions import ValidationError
        from django.db.models import ProtectedError
        from .admin import AccessKeyAdminForm
        from .models import Organisation
        org = Organisation.objects.create(name='Org')
        data = {'organisation': org.pk, 'department': self.cs.pk, 'forms': [self.eill.pk], 'is_active': True}
        self.assertIn('forms', AccessKeyAdminForm(data).errors)
        self.assertTrue(AccessKeyAdminForm({**data, 'forms': [self.wdai.pk]}).is_valid())
        self.key(self.cs)
        self.cs.audience.all().delete()
        with self.assertRaises((ValidationError, ProtectedError)), transaction.atomic():
            self.cs.delete()
        root = User.objects.create_superuser('root@example.com', 'pw', name='Root')
        self.client.force_login(root)
        for url in ('/admin/forms/accesskey/', '/admin/forms/accesskey/add/'):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_shared_key_can_submit_repeatedly_single_use_only_once(self):
        epa = Form.objects.get(instrument_code='EPA', type='pilot')
        body = {'consent_acknowledged': True, 'answers': [
            {'question': q.pk, 'option': q.options.first().pk} for q in epa.questions.all()]}
        for single, statuses in ((False, [201, 201, 201]), (True, [201, 403, 403])):
            key = self.key(self.hr, [epa], is_single_use=single)
            url = f'/api/assessments/{key.key}/forms/{epa.pk}/submit/'
            self.assertEqual([self.client.post(url, body, content_type='application/json').status_code for _ in range(3)], statuses)


class CampaignKeyTrickleDownTests(TestCase):
    """A campaign key takes company, tier and forms from its campaign, and is shared by many people."""

    def setUp(self):
        from django.core.cache import cache
        from django.core.management import call_command
        from .models import AssessmentCampaign, Organisation, Role
        cache.clear()
        User.objects.create_user('a@example.com', 'pw', name='A', role='admin')
        call_command('seed_efiova', verbosity=0)
        self.client.defaults['HTTP_HOST'] = 'localhost'
        self.org = Organisation.objects.create(name='Acme')
        self.epa, self.wdai, self.eill = [Form.objects.get(instrument_code=c, type='pilot') for c in ('EPA', 'WDAI', 'EILL')]
        self.campaign = AssessmentCampaign.objects.create(
            organisation=self.org, name='March', package_tier='pilot', status='active')
        self.campaign.forms.set([self.epa, self.wdai, self.eill])
        self.cs = Role.objects.get(slug='customer-service')

    def codes(self, key):
        return [f['instrument_code'] for f in self.client.get(f'/api/assessments/{key.key}/').json()['forms']]

    def test_everything_comes_from_the_campaign(self):
        key = AccessKey.objects.create(campaign=self.campaign, department=self.cs)
        self.assertEqual((key.company_name, key.organisation, key.group_label, key.has_pilot_access, key.is_single_use),
                         ('Acme', self.org, 'Customer Service', True, False))
        self.assertEqual(self.codes(key), ['EPA', 'WDAI'])        # EILL is n/a for Customer Service
        listed = self.client.get('/api/forms/', HTTP_X_ACCESS_KEY=str(key.key)).json()
        self.assertEqual(len(listed.get('results', listed)), 2)
        self.campaign.forms.remove(self.wdai)                     # later campaign edits flow through
        self.assertEqual(self.codes(key), ['EPA'])
        self.campaign.status = 'closed'
        self.campaign.save()
        self.assertEqual(self.codes(key), [])

    def test_keys_in_one_campaign_can_open_different_forms(self):
        from rest_framework.test import APIClient
        one = AccessKey.objects.create(campaign=self.campaign)
        one.forms.set([self.epa])
        two = AccessKey.objects.create(campaign=self.campaign)
        two.forms.set([self.wdai, self.eill])
        self.assertEqual((self.codes(one), self.codes(two)), (['EPA'], ['WDAI', 'EILL']))
        self.assertEqual(self.client.get(f'/api/assessments/{one.key}/forms/{self.wdai.pk}/').status_code, 404)
        api = APIClient(HTTP_HOST='localhost')
        api.force_authenticate(User.objects.get(email='a@example.com'))
        url = f'/api/campaigns/{self.campaign.pk}/access-keys/'
        r = api.post(url, {'form_ids': [self.wdai.pk]}, format='json')
        self.assertEqual(self.codes(AccessKey.objects.get(key=r.json()['keys'][0])), ['WDAI'])
        outside = Form.objects.get(instrument_code='CRI', type='pilot')
        self.assertEqual(api.post(url, {'form_ids': [outside.pk]}, format='json').status_code, 400)

    def test_many_people_many_forms_one_key(self):
        key = AccessKey.objects.create(campaign=self.campaign, department=self.cs)
        for form in (self.epa, self.wdai):
            body = {'consent_acknowledged': True, 'answers': [
                {'question': q.pk, 'option': q.options.first().pk} for q in form.questions.all()]}
            for _ in range(15):                                   # more than the old 20-per-hour cap in total
                r = self.client.post(f'/api/assessments/{key.key}/forms/{form.pk}/submit/', body, content_type='application/json')
                self.assertEqual(r.status_code, 201)
        self.assertEqual(Submission.objects.filter(campaign=self.campaign, group_label='Customer Service',
                                                   submitted_by__isnull=True).count(), 30)

    def test_bulk_api_creates_shared_department_keys(self):
        from rest_framework.test import APIClient
        api = APIClient(HTTP_HOST='localhost')
        api.force_authenticate(User.objects.get(email='a@example.com'))
        r = api.post(f'/api/campaigns/{self.campaign.pk}/access-keys/', {'department': 'hr'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        key = AccessKey.objects.get(key=r.json()['keys'][0])
        self.assertEqual((key.is_single_use, key.form, key.group_label, key.company_name), (False, None, 'HR', 'Acme'))

    def test_admin_company_dropdown_and_rules(self):
        from .admin import AccessKeyAdminForm
        self.assertIn('organisation', AccessKeyAdminForm({'is_active': True}).errors)
        self.assertTrue(AccessKeyAdminForm({'organisation': self.org.pk}).is_valid())
        self.assertTrue(AccessKeyAdminForm({'campaign': self.campaign.pk}).is_valid())
        self.assertTrue(AccessKeyAdminForm({'campaign': self.campaign.pk, 'forms': [self.epa.pk]}).is_valid())
        outside = Form.objects.get(instrument_code='CRI', type='pilot')
        self.assertIn('forms', AccessKeyAdminForm({'campaign': self.campaign.pk, 'forms': [outside.pk]}).errors)
        self.client.force_login(User.objects.create_superuser('root@example.com', 'pw', name='Root'))
        key = AccessKey.objects.create(campaign=self.campaign)
        for url in ('/admin/forms/accesskey/add/', f'/admin/forms/accesskey/{key.pk}/change/',
                    f'/admin/forms/assessmentcampaign/{self.campaign.pk}/change/'):
            self.assertEqual(self.client.get(url).status_code, 200, url)


class SubmissionExcelExportTests(EfiovaModelTestBase):
    def setUp(self):
        super().setUp()
        self.epa, self.question = self.make_form('EPA', order=101)
        self.key = AccessKey.objects.create(company_name='Acme')
        self.sub = Submission.objects.create(form=self.epa, access_key=self.key, group_label='HR')
        Answer.objects.create(submission=self.sub, question=self.question, answer_text='=1+1', numeric_value=4, score=4)
        Submission.objects.create(form=self.epa, group_label='Operations')
        self.root = User.objects.create_superuser('root@example.com', 'pw', name='Root')
        self.client.force_login(self.root)
        self.client.defaults['HTTP_HOST'] = 'localhost'

    def book(self, response):
        import io
        from openpyxl import load_workbook
        self.assertEqual(response.status_code, 200)
        self.assertIn('.xlsx', response['Content-Disposition'])
        return load_workbook(io.BytesIO(response.content))

    def rows(self, response, sheet='Answers'):
        values = [list(r) for r in self.book(response)[sheet].iter_rows(values_only=True)]
        return [dict(zip(values[0], row)) for row in values[1:]]

    def test_answers_have_text_and_number_and_no_full_key(self):
        response = self.client.get('/admin/forms/submission/export/')
        row = self.rows(response)[0]
        self.assertEqual((row['Answer'], row['Numeric value'], row['Company'], row['Department']), ('=1+1', 4, 'Acme', 'HR'))
        self.assertEqual(row['Access key'], str(self.key.key)[:8])
        self.assertEqual(self.book(response)['Answers']['Q2'].data_type, 's')   # not run as a formula

    def test_filters_apply_to_the_download(self):
        url = '/admin/forms/submission/export/'
        self.assertEqual(len(self.rows(self.client.get(url), 'Submissions')), 2)
        for query in ('?department=HR', '?company=Acme', f'?access_key__id__exact={self.key.pk}'):
            self.assertEqual(len(self.rows(self.client.get(url + query), 'Submissions')), 1, query)
        self.assertEqual(self.rows(self.client.get(url + '?from=2999-01-01'), 'Submissions'), [])
        self.assertEqual(len(self.rows(self.client.get(url + '?to=2999-01-01'), 'Submissions')), 2)

    def test_action_and_list_page(self):
        response = self.client.post('/admin/forms/submission/', {'action': 'download_excel', '_selected_action': [self.sub.pk]})
        self.assertEqual(len(self.rows(response, 'Submissions')), 1)
        html = self.client.get('/admin/forms/submission/?from=2000-01-01&department=HR').content.decode()
        self.assertIn('export/?', html)
        self.assertIn('name="from"', html)

    def test_needs_permission(self):
        staff = User.objects.create_user('s@example.com', 'pw', name='S', role='staff')
        staff.is_staff = True
        staff.save()
        self.client.force_login(staff)
        self.assertEqual(self.client.get('/admin/forms/submission/export/').status_code, 403)
