"""Progress of a learner through a course, read from the records the platform already keeps.

A lesson counts as assessed when it is published and its assessment has at least one question.
Progress is the share of assessed lessons the learner has passed. A course with a project brief
also needs the project graded Passed before it is complete (the same rule certificates use)."""
from django.db.models import Count, Max, Q

from courses.models import Lesson, ProjectSubmission
from quizzes.models import Attempt


def _assessed(lessons):
    return [l for l in lessons if getattr(l, 'question_count', 0)]


def course_lessons(course):
    """Published lessons of a course in reading order, each with its question count."""
    return list(
        Lesson.objects.filter(module__course=course, status='published')
        .select_related('module')
        .annotate(question_count=Count('quiz__questions', distinct=True))
        .order_by('module__order', 'module__id', 'order', 'id')
    )


def lesson_results(user, lessons):
    """Per lesson: attempts, best score, passed, last attempt time."""
    rows = (
        Attempt.objects.filter(user=user, quiz__lesson__in=lessons, submitted_at__isnull=False)
        .values('quiz__lesson_id')
        .annotate(attempts=Count('id'), best=Max('score'), last=Max('submitted_at'),
                  passes=Count('id', filter=Q(passed=True)))
    )
    return {r['quiz__lesson_id']: r for r in rows}


def summary(user, course, lessons=None, results=None):
    lessons = course_lessons(course) if lessons is None else lessons
    results = lesson_results(user, lessons) if results is None else results
    assessed = _assessed(lessons)
    passed = sum(1 for l in assessed if results.get(l.id, {}).get('passes'))
    last = max((r['last'] for r in results.values() if r.get('last')), default=None)
    has_project = bool((course.project_brief or '').strip())
    project = (ProjectSubmission.objects.filter(user=user, course=course)
               .order_by('-submitted_at').values('status', 'score_percent', 'submitted_at', 'graded_at').first())
    percent = round(100 * passed / len(assessed)) if assessed else None
    complete = bool(assessed or has_project) and passed == len(assessed) and (
        not has_project or (project or {}).get('status') == 'passed')
    return {
        'passed_lesson_ids': [l.id for l in assessed if results.get(l.id, {}).get('passes')],
        'lessons': len(lessons),
        'assessed_lessons': len(assessed),
        'assessments_passed': passed,
        'percent': percent,
        'last_activity': last,
        'has_project': has_project,
        'project': project,
        'complete': complete,
    }
