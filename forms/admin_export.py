"""Excel download of submissions, and the admin filters that go with it."""
from django.contrib import admin
from django.db.models import Prefetch
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from .models import Answer

SUBMISSION_COLUMNS = [
    ('Submission ID', 14), ('Submitted', 18), ('Company', 28), ('Campaign', 28), ('Department', 26),
    ('Access key', 12), ('Instrument', 12), ('Version', 9), ('Tier', 8), ('Form', 50), ('Process name', 24),
]
ANSWER_COLUMNS = [
    ('Item no.', 9), ('Item code', 16), ('Dimension', 24), ('Polarity', 10), ('Question', 70),
    ('Answer', 50), ('Numeric value', 14), ('Not applicable / not visible', 16),
]


def _submission_row(s):
    key, form = s.access_key, s.form
    company = (key.company_name if key else None) or (s.campaign.organisation.name if s.campaign else '')
    submitted = timezone.localtime(s.submitted_at).replace(tzinfo=None, second=0, microsecond=0)
    if s.is_anonymous_instrument:
        submitted = s.submitted_at.date()  # only the day is ever stored for anonymous instruments
    return [
        s.pk, submitted, company, s.campaign.name if s.campaign else '', s.group_label,
        str(key.key)[:8] if key else '',  # never the whole key: anyone holding it can submit
        form.instrument_code, form.version, form.package_tier, form.title, s.process_name,
    ]


def _answer_row(a):
    q = a.question
    return [
        q.item_number or q.order, q.item_code, q.dimension, q.polarity, q.question_text,
        a.answer_text, a.numeric_value, 'Yes' if a.is_not_applicable else '',
    ]


def _write_sheet(sheet, columns, rows):
    sheet.append([name for name, _ in columns])
    for row in rows:
        sheet.append([ILLEGAL_CHARACTERS_RE.sub('', v) if isinstance(v, str) else v for v in row])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = 's'  # respondent text such as "=HYPERLINK(...)" must never run as a formula
                cell.alignment = Alignment(wrap_text=True, vertical='top')
    for index, (_, width) in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    sheet.freeze_panes = 'B2'
    sheet.auto_filter.ref = sheet.dimensions  # sort and filter buttons in Excel


def excel_response(queryset):
    """One row per answer (sheet "Answers") plus one per submission, in the queryset's order."""
    submissions = list(queryset.select_related('form', 'campaign__organisation', 'access_key').prefetch_related(
        Prefetch('answers', queryset=Answer.objects.select_related('question').order_by('question__order', 'question__id'))))
    book = Workbook()
    answers_sheet = book.active
    answers_sheet.title = 'Answers'
    _write_sheet(answers_sheet, SUBMISSION_COLUMNS + ANSWER_COLUMNS,
                 (_submission_row(s) + _answer_row(a) for s in submissions for a in s.answers.all()))
    _write_sheet(book.create_sheet('Submissions'), SUBMISSION_COLUMNS, (_submission_row(s) for s in submissions))

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="submissions-{timezone.localdate():%Y-%m-%d}.xlsx"'
    book.save(response)
    return response


class DepartmentFilter(admin.SimpleListFilter):
    title = 'department'
    parameter_name = 'department'

    def lookups(self, request, model_admin):
        labels = model_admin.model.objects.exclude(group_label='').values_list('group_label', flat=True)
        return [(label, label) for label in sorted(set(labels))]

    def queryset(self, request, queryset):
        return queryset.filter(group_label=self.value()) if self.value() else queryset


class CompanyFilter(admin.SimpleListFilter):
    title = 'company'
    parameter_name = 'company'

    def lookups(self, request, model_admin):
        names = model_admin.model.objects.values_list('access_key__company_name', flat=True)
        return [(name, name) for name in sorted({n for n in names if n})]

    def queryset(self, request, queryset):
        return queryset.filter(access_key__company_name=self.value()) if self.value() else queryset


class SubmittedBetweenFilter(admin.ListFilter):
    """From / to date boxes, for any range."""
    title = 'date range'
    template = 'admin/forms/date_range_filter.html'
    PARAMS = ('from', 'to')

    def __init__(self, request, params, model, model_admin):
        super().__init__(request, params, model, model_admin)
        for name in self.PARAMS:
            if name in params:
                value = params.pop(name)
                self.used_parameters[name] = value[-1] if isinstance(value, list) else value

    def has_output(self):
        return True

    def expected_parameters(self):
        return list(self.PARAMS)

    def _date(self, name):
        try:
            return parse_date(self.used_parameters.get(name) or '')
        except ValueError:
            return None

    def queryset(self, request, queryset):
        if self._date('from'):
            queryset = queryset.filter(submitted_at__date__gte=self._date('from'))
        if self._date('to'):
            queryset = queryset.filter(submitted_at__date__lte=self._date('to'))
        return queryset

    def choices(self, changelist):
        yield {
            'from': self.used_parameters.get('from', ''),
            'to': self.used_parameters.get('to', ''),
            'others': [(k, v) for k, v in changelist.params.items() if k not in (*self.PARAMS, 'p')],
        }
