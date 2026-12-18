"""
Public, access-key based respondent API for EFIOVA forms.

    GET  /api/assessments/<access_key>/                      forms the key opens (with questions and options)
    GET  /api/assessments/<access_key>/forms/<id>/           one of them
    POST /api/assessments/<access_key>/forms/<id>/submit/    submit answers

Privacy: a Submission never stores the IP address or user agent. It records the key it came from (admin-only) unless
that would identify one respondent: a single-use key on an anonymous instrument is never linked. A single-use key
records only that it was used (at midnight). Group label (the key's department) comes from the key, never the body.
"""
import uuid

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from .models import AccessKey, Answer, Form, Question, QuestionOption, Submission
from .utils import get_accessible_forms

MAX_TEXT_LENGTH = 5000
MAX_PROCESS_NAME_LENGTH = 255
INVALID_KEY = {'error': 'Invalid or expired access key.'}


class KeyAndAddressThrottle(AnonRateThrottle):
    """Counted per key and address: one key is shared by many people, often behind one office address."""

    def get_cache_key(self, request, view):
        ident = f'{view.kwargs.get("access_key")}:{self.get_ident(request)}'
        return self.cache_format % {'scope': self.scope, 'ident': ident}


class AssessmentReadThrottle(KeyAndAddressThrottle):
    scope = 'assessment_read'


class AssessmentSubmitThrottle(KeyAndAddressThrottle):
    scope = 'assessment_submit'


# --- serializers: only what a respondent needs. No polarity, dimension, construct key or scores. ---

class RespondentOptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuestionOption
        fields = ['id', 'value', 'numeric_value', 'is_not_applicable']


class RespondentQuestionSerializer(serializers.ModelSerializer):
    options = RespondentOptionSerializer(many=True, read_only=True)

    class Meta:
        model = Question
        fields = ['id', 'item_number', 'question_text', 'question_type', 'required', 'order', 'options']


class RespondentFormSerializer(serializers.ModelSerializer):
    questions = RespondentQuestionSerializer(many=True, read_only=True)
    package_tier = serializers.CharField(read_only=True)
    intended_for = serializers.SerializerMethodField()
    company_name = serializers.SerializerMethodField()

    class Meta:
        model = Form
        fields = ['id', 'title', 'description', 'instrument_code', 'instrument_name', 'version', 'package_tier',
                  'form_group', 'intended_for', 'company_name', 'allocation_guidance', 'respondent_role', 'reference_period', 'instructions', 'privacy_notice',
                  'scale_type', 'na_option', 'is_attributable', 'questions']

    def get_intended_for(self, obj):
        return obj.labels_for(self.context.get('department_id'))

    def get_company_name(self, obj):
        return self.context.get('company_name')


# --- access ---

def _resolve_key(key_string):
    try:
        key = AccessKey.objects.select_related('campaign', 'form', 'department').get(key=uuid.UUID(str(key_string)))
    except (ValueError, AccessKey.DoesNotExist):
        return None
    return key if key.is_valid() else None


def _forms_for_key(key):
    """EFIOVA forms this key may open."""
    return get_accessible_forms(key)['forms'].exclude(instrument_code='')


def _context(key):
    return {'department_id': key.department_id, 'company_name': key.company_name}


def _forms_queryset(key):
    return _forms_for_key(key).prefetch_related('questions__options', 'audience__role').order_by('order', 'id')


class AssessmentListView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [AssessmentReadThrottle]
    authentication_classes = []

    def get(self, request, access_key):
        key = _resolve_key(access_key)
        if key is None:
            return Response(INVALID_KEY, status=status.HTTP_403_FORBIDDEN)
        forms = _forms_queryset(key)
        group = request.query_params.get('form_group')
        if group:
            forms = forms.filter(form_group=group)
        return Response({
            'company_name': key.company_name,
            'expires_at': key.expires_at,
            'department': key.department.name if key.department_id else None,
            'forms': RespondentFormSerializer(forms, many=True, context=_context(key)).data,
        })


class AssessmentDetailView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [AssessmentReadThrottle]
    authentication_classes = []

    def get(self, request, access_key, form_id):
        key = _resolve_key(access_key)
        if key is None:
            return Response(INVALID_KEY, status=status.HTTP_403_FORBIDDEN)
        form = _forms_queryset(key).filter(pk=form_id).first()
        if form is None:
            return Response({'error': 'This form is not available for this access key.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(RespondentFormSerializer(form, context=_context(key)).data)


# --- submission ---

class AnswerInputSerializer(serializers.Serializer):
    question = serializers.IntegerField()
    option = serializers.IntegerField(required=False, allow_null=True)
    numeric_value = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=5)
    is_not_applicable = serializers.BooleanField(required=False, default=False)
    answer_text = serializers.CharField(required=False, allow_blank=True, default='', max_length=MAX_TEXT_LENGTH)


class SubmissionInputSerializer(serializers.Serializer):
    consent_acknowledged = serializers.BooleanField()
    process_name = serializers.CharField(required=False, allow_blank=True, default='', max_length=MAX_PROCESS_NAME_LENGTH)
    answers = AnswerInputSerializer(many=True)

    def validate_consent_acknowledged(self, value):
        if not value:
            raise serializers.ValidationError('The privacy notice must be acknowledged before submitting.')
        return value


def _resolve_answer(question, data):
    """Return (numeric_value, is_not_applicable, answer_text, score) for one answer, or raise ValueError."""
    if question.question_type in ('likert', 'select'):
        options = list(question.options.all())
        option = None
        if data.get('option') is not None:
            option = next((o for o in options if o.id == data['option']), None)
            if option is None:
                raise ValueError('That option does not belong to this question.')
        elif data.get('is_not_applicable'):
            option = next((o for o in options if o.is_not_applicable), None)
            if option is None:
                raise ValueError('This question has no "cannot answer" option.')
        elif data.get('numeric_value') is not None:
            option = next((o for o in options if o.numeric_value == data['numeric_value']), None)
            if option is None:
                raise ValueError('That value is not one of this question\'s options.')
        else:
            raise ValueError('Choose one of the options.')
        return option.numeric_value, option.is_not_applicable, option.value, float(option.score)
    # free text
    text = (data.get('answer_text') or '').strip()
    return None, False, text, None


def _validate_answers(form, answers):
    questions = {q.id: q for q in form.questions.all()}
    resolved, errors, seen = [], {}, set()
    for data in answers:
        qid = data['question']
        question = questions.get(qid)
        if question is None:
            errors[qid] = 'This question is not part of the form.'
            continue
        if qid in seen:
            errors[qid] = 'Answered more than once.'
            continue
        seen.add(qid)
        try:
            numeric, na, text, score = _resolve_answer(question, data)
        except ValueError as exc:
            errors[qid] = str(exc)
            continue
        if question.question_type not in ('likert', 'select') and not text:
            continue  # blank text counts as unanswered; checked against `required` below
        resolved.append(Answer(question=question, numeric_value=numeric, is_not_applicable=na,
                               answer_text=text, score=score))
    for q in questions.values():
        if q.required and q.id not in {a.question_id for a in resolved} and q.id not in errors:
            errors[q.id] = 'This question is required.'
    return resolved, errors


class AssessmentSubmitView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [AssessmentSubmitThrottle]
    authentication_classes = []  # a stray session or token must never attach an identity to a submission

    def post(self, request, access_key, form_id):
        serializer = SubmissionInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        key = _resolve_key(access_key)
        if key is None:
            return Response(INVALID_KEY, status=status.HTTP_403_FORBIDDEN)
        form = _forms_queryset(key).filter(pk=form_id).first()
        if form is None:
            return Response({'error': 'This form is not available for this access key.'}, status=status.HTTP_404_NOT_FOUND)

        if data['process_name'] and form.instrument_code != 'CPDA':
            return Response({'process_name': 'Only CPDA submissions carry a process name.'}, status=status.HTTP_400_BAD_REQUEST)

        answers, errors = _validate_answers(form, data['answers'])
        if errors:
            return Response({'answers': {str(k): v for k, v in errors.items()}}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            if key.is_single_use:
                # lock the key row so two simultaneous requests cannot both use it
                locked = AccessKey.objects.select_for_update().get(pk=key.pk)
                if not locked.is_valid():
                    return Response(INVALID_KEY, status=status.HTTP_403_FORBIDDEN)
                locked.used_at = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
                locked.save(update_fields=['used_at'])

            # A reusable key identifies a group, so linking it is group attribution. A single-use key identifies one
            # person, so it is only linked on attributable forms (EILL, CPDA, scenario labs).
            link_key = form.is_attributable or not key.is_single_use
            submission = Submission(
                form=form, access_key=key if link_key else None, campaign=key.campaign if key.campaign_id else None,
                group_label=key.group_label if key.campaign_id or key.department_id else '',
                process_name=data['process_name'], consent_acknowledged=True,
            )
            submission.save()
            for answer in answers:
                answer.submission = submission
            Answer.objects.bulk_create(answers)

        return Response({'status': 'submitted', 'form': form.id}, status=status.HTTP_201_CREATED)
