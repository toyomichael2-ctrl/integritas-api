"""Who may see what in a course.

Public visitors and learners see published courses, modules and lessons only, without the lesson
media. Lesson media (videos, study documents) reach a learner only through the learner endpoints,
and only once the learner holds an active enrolment in the course. Admins and support staff see
everything; tutors see the lessons assigned to them.
"""
from django.shortcuts import get_object_or_404

from authentication.permissions import is_admin, is_staff_member, is_tutor

MEDIA_FIELDS = ('video_url', 'material_url', 'additional_videos', 'additional_materials')


def sees_everything(user):
    """Staff see drafts and lesson media in the catalogue and management endpoints."""
    return is_staff_member(user)


def lesson_by_key(key, queryset=None):
    """Find a lesson by numeric id or by slug: the new site links by id, the old app by slug."""
    from .models import Lesson
    qs = queryset if queryset is not None else Lesson.objects.all()
    key = str(key)
    if key.isdigit():
        found = qs.filter(pk=int(key)).first()
        if found:
            return found
    return get_object_or_404(qs, slug=key)


def course_by_key(key):
    from .models import Course
    key = str(key)
    if key.isdigit():
        found = Course.objects.filter(pk=int(key)).first()
        if found:
            return found
    return get_object_or_404(Course, slug=key)


def can_manage_lesson(user, lesson):
    """Admins manage every lesson; a tutor manages only the lessons assigned to them."""
    if is_admin(user):
        return True
    return is_tutor(user) and lesson.assigned_tutor_id == user.id


def foundational_completed(user):
    """True when the learner has finished a Foundational course: an active enrolment and every
    published lesson's assessment passed. Kept identical to the rule the progress endpoint used."""
    from .models import Course, Lesson
    from enrollments.models import Enrollment
    from quizzes.models import Quiz

    foundational = Course.objects.filter(track='foundational')
    if not foundational.exists():
        return True
    for course in foundational:
        if not Enrollment.objects.filter(user=user, course=course, status='active').exists():
            continue
        lesson_ids = list(Lesson.objects.filter(module__course=course, status='published').values_list('id', flat=True))
        if not lesson_ids:
            return True
        quizzes = Quiz.objects.filter(lesson_id__in=lesson_ids, questions__isnull=False).distinct()
        total = quizzes.count()
        passed = quizzes.filter(attempt__user=user, attempt__passed=True).distinct().count()
        if total > 0 and passed >= total:
            return True
    return False


def lesson_access(user, lesson):
    """(allowed, message) for a learner opening a lesson's content."""
    from enrollments.models import Enrollment

    if sees_everything(user) or can_manage_lesson(user, lesson):
        return True, ''
    course = lesson.module.course
    if lesson.status != 'published' or course.status != 'published':
        return False, 'This lesson is not available yet.'
    if not Enrollment.objects.filter(user=user, course=course, status='active').exists():
        return False, 'Enrol in this course to open its lessons.'
    if course.track == 'experta' and not foundational_completed(user):
        return False, 'Complete the Foundational Track to open the Exemplar Series.'
    return True, ''
