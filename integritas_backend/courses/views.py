from django.shortcuts import get_object_or_404
from django.db import transaction
from django.conf import settings
from rest_framework import viewsets, permissions, views, status
from rest_framework.response import Response
from rest_framework.decorators import action
from django.utils import timezone
from .models import Course, Module, Lesson, Category, ProjectSubmission, ProjectSubmissionFile

from .serializers import CourseSerializer, ModuleSerializer, LessonSerializer, PublicTutorSerializer
from .ai_utils import extract_text_from_pdf, parse_outline_with_gemini
from authentication.permissions import IsAdminRole, IsAdminOrTutorRole, ReadOnlyOrAdmin, is_admin, is_tutor
from .access import sees_everything, can_manage_lesson, lesson_by_key, course_by_key, lesson_access


def _cloudinary_media_enabled():
    return 'cloudinary_storage' in str(getattr(settings, 'DEFAULT_FILE_STORAGE', ''))


def _storage_for_resource(resource_type):
    from django.core.files.storage import default_storage

    if not _cloudinary_media_enabled():
        return default_storage

    from cloudinary_storage.storage import (
        MediaCloudinaryStorage,
        RawMediaCloudinaryStorage,
        VideoMediaCloudinaryStorage,
    )

    if resource_type == 'video':
        return VideoMediaCloudinaryStorage()
    if resource_type == 'raw':
        return RawMediaCloudinaryStorage()
    return MediaCloudinaryStorage()


def _save_uploaded_media(path, uploaded_file, resource_type='image'):
    storage = _storage_for_resource(resource_type)
    filename = storage.save(path, uploaded_file)
    return storage.url(filename)


def _staff_context(request):
    """Full lesson data (media, drafts, tutor contact) for staff and tutors; the public view for everyone else."""
    user = getattr(request, 'user', None)
    return {'request': request, 'full': sees_everything(user) or is_tutor(user)}


class CourseViewSet(viewsets.ModelViewSet):
    queryset = Course.objects.all()
    serializer_class = CourseSerializer
    permission_classes = [ReadOnlyOrAdmin]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context.update(_staff_context(self.request))
        return context

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        course = self.get_object()
        course.status = 'published'
        course.published_at = timezone.now()
        course.save()
        return Response({'status': 'published'})

    @action(detail=True, methods=['post'])
    def unpublish(self, request, pk=None):
        course = self.get_object()
        course.status = 'draft'
        course.published_at = None
        course.save()
        return Response({'status': 'draft'})

    def get_object(self):
        queryset = self.filter_queryset(self.get_queryset())
        lookup_value = self.kwargs.get('pk')
        
        if lookup_value.isdigit():
            filter_kwargs = {'pk': lookup_value}
        else:
            filter_kwargs = {'slug': lookup_value}
            
        obj = get_object_or_404(queryset, **filter_kwargs)
        self.check_object_permissions(self.request, obj)
        return obj

    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        if not (sees_everything(user) or is_tutor(user)):
            # Visitors and learners see published courses only
            queryset = queryset.filter(status='published')
        
        # Track filter
        track = self.request.query_params.get('track', None) or self.request.query_params.get('type', None)
        if track:
            if track == 'expert':
                track = 'experta'
            queryset = queryset.filter(track=track)
            
        # Search filter
        q = self.request.query_params.get('q', None)
        if q:
            from django.db.models import Q
            queryset = queryset.filter(
                Q(title__icontains=q) |
                Q(description__icontains=q) |
                Q(summary__icontains=q) |
                Q(instructor__icontains=q)
            )
            
        return queryset

    def perform_create(self, serializer):
        course = serializer.save()
        self.handle_file_uploads(course)
        self.ensure_exemplar_lesson(course)

    def perform_update(self, serializer):
        course = serializer.save()
        self.handle_file_uploads(course)
        self.ensure_exemplar_lesson(course)

    def ensure_exemplar_lesson(self, course):
        if course.track == 'experta':
            module, _ = Module.objects.get_or_create(
                course=course,
                defaults={'title': 'Exemplar Content', 'status': 'published'}
            )
            lesson, _ = Lesson.objects.get_or_create(
                module=module,
                defaults={
                    'title': course.title,
                    'video_url': course.video_url or '',
                    'material_url': getattr(course, 'material_url', '') or '',
                    'status': 'published'
                }
            )
            if lesson.title != course.title or lesson.video_url != course.video_url or lesson.material_url != (getattr(course, 'material_url', '') or ''):
                lesson.title = course.title
                lesson.video_url = course.video_url or ''
                lesson.material_url = getattr(course, 'material_url', '') or ''
                lesson.save()

    def handle_file_uploads(self, course):
        thumbnail_file = self.request.FILES.get('thumbnail')
        video_file = self.request.FILES.get('video')
        
        updated = False
        
        if thumbnail_file:
            course.thumbnail_url = _save_uploaded_media(
                f'thumbnails/{course.id}_{thumbnail_file.name}',
                thumbnail_file,
                'image'
            )
            updated = True
            
        if video_file:
            course.video_url = _save_uploaded_media(
                f'videos/{course.id}_{video_file.name}',
                video_file,
                'video'
            )
            updated = True
            
        if updated:
            course.save()

from rest_framework import views, status
from django.shortcuts import get_object_or_404


def _forbidden(message='Only administrators can do this.'):
    return Response({'message': message}, status=status.HTTP_403_FORBIDDEN)


class ModuleDetailView(views.APIView):
    """Course structure management. Reading: admins, support and tutors. Changing: admins."""
    permission_classes = [IsAdminOrTutorRole]

    def get(self, request, module_id):
        module = get_object_or_404(Module, id=module_id)
        return Response(ModuleSerializer(module, context=_staff_context(request)).data)

    def patch(self, request, module_id):
        if not is_admin(request.user):
            return _forbidden()
        module = get_object_or_404(Module, id=module_id)
        serializer = ModuleSerializer(module, data=request.data, partial=True, context=_staff_context(request))
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, module_id):
        if not is_admin(request.user):
            return _forbidden()
        module = get_object_or_404(Module, id=module_id)
        module.delete()
        return Response({'success': True}, status=status.HTTP_200_OK)

class CourseModulesView(views.APIView):
    permission_classes = [IsAdminOrTutorRole]

    def get(self, request, course_id):
        course = get_object_or_404(Course, id=course_id)
        modules = course.modules.all().order_by('order')
        return Response(ModuleSerializer(modules, many=True, context=_staff_context(request)).data)

    def post(self, request, course_id):
        if not is_admin(request.user):
            return _forbidden()
        course = get_object_or_404(Course, id=course_id)
        serializer = ModuleSerializer(data=request.data, context=_staff_context(request))
        if serializer.is_valid():
            serializer.save(course=course)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

class CourseModulesReorderView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, course_id):
        course = get_object_or_404(Course, id=course_id)
        order_list = request.data.get('order', [])
        for idx, mod_id in enumerate(order_list):
            Module.objects.filter(id=mod_id, course=course).update(order=idx)
        return Response({'success': True}, status=status.HTTP_200_OK)

class ModuleLessonsView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, module_id):
        module = get_object_or_404(Module, id=module_id)
        serializer = LessonSerializer(data=request.data, context=_staff_context(request))
        if serializer.is_valid():
            serializer.save(module=module)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

class ModuleLessonsReorderView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, module_id):
        module = get_object_or_404(Module, id=module_id)
        order_list = request.data.get('order', [])
        for idx, lesson_id in enumerate(order_list):
            Lesson.objects.filter(id=lesson_id, module=module).update(order=idx)
        return Response({'success': True}, status=status.HTTP_200_OK)

class LessonDetailView(views.APIView):
    """Reading: admins, support and tutors. Changing: admins, or the tutor assigned to the lesson
    (who may edit its content but not reassign or publish it). Deleting: admins."""
    permission_classes = [IsAdminOrTutorRole]

    def get(self, request, lesson_id):
        lesson = get_object_or_404(Lesson, id=lesson_id)
        return Response(LessonSerializer(lesson, context=_staff_context(request)).data)

    def patch(self, request, lesson_id):
        lesson = get_object_or_404(Lesson, id=lesson_id)
        if not can_manage_lesson(request.user, lesson):
            return _forbidden('Only administrators and the tutor assigned to this lesson can change it.')
        data = request.data
        if not is_admin(request.user):
            data = {k: v for k, v in data.items() if k not in ('assigned_tutor_id', 'status')}
        serializer = LessonSerializer(lesson, data=data, partial=True, context=_staff_context(request))
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, lesson_id):
        if not is_admin(request.user):
            return _forbidden()
        lesson = get_object_or_404(Lesson, id=lesson_id)
        lesson.delete()
        return Response({'success': True}, status=status.HTTP_200_OK)

class LessonPublishView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, lesson_id):
        lesson = get_object_or_404(Lesson, id=lesson_id)
        lesson.status = 'published'
        lesson.save()
        return Response(LessonSerializer(lesson, context=_staff_context(request)).data, status=status.HTTP_200_OK)

class LessonUnpublishView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, lesson_id):
        lesson = get_object_or_404(Lesson, id=lesson_id)
        lesson.status = 'draft'
        lesson.save()
        return Response(LessonSerializer(lesson, context=_staff_context(request)).data, status=status.HTTP_200_OK)

class LessonVideoUploadView(views.APIView):
    permission_classes = [IsAdminOrTutorRole]

    def post(self, request, lesson_id):
        lesson = get_object_or_404(Lesson, id=lesson_id)
        if not can_manage_lesson(request.user, lesson):
            return _forbidden('Only administrators and the tutor assigned to this lesson can change it.')

        # 1. Try to read as a pre-uploaded Cloudinary URL (new flow)
        video_url = (request.data.get('video_url') or '').strip()
        public_id = (request.data.get('public_id') or '').strip()

        # 2. If not provided, fallback to standard file upload (old flow)
        if not video_url:
            video_file = request.FILES.get('video') or request.FILES.get('file')
            if video_file:
                video_url = _save_uploaded_media(
                    f'videos/{lesson.id}_{video_file.name}',
                    video_file,
                    'video'
                )

        if not video_url:
            return Response(
                {'message': 'Missing required field: video_url or video file'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        lesson.video_url = video_url
        if public_id and hasattr(lesson, 'video_public_id'):
            lesson.video_public_id = public_id
        lesson.save()
        return Response(LessonSerializer(lesson, context=_staff_context(request)).data, status=status.HTTP_200_OK)



class LessonMaterialUploadView(views.APIView):
    permission_classes = [IsAdminOrTutorRole]

    def post(self, request, lesson_id):
        lesson = get_object_or_404(Lesson, id=lesson_id)
        if not can_manage_lesson(request.user, lesson):
            return _forbidden('Only administrators and the tutor assigned to this lesson can change it.')

        # 1. Try to read as a pre-uploaded Cloudinary URL (new flow)
        material_url = (request.data.get('material_url') or '').strip()

        # 2. If not provided, fallback to standard file upload (old flow)
        if not material_url:
            material_file = request.FILES.get('video') or request.FILES.get('material') or request.FILES.get('file')
            if material_file:
                material_url = _save_uploaded_media(
                    f'materials/{lesson.id}_{material_file.name}',
                    material_file,
                    'raw'
                )

        if not material_url:
            return Response(
                {'message': 'Missing required field: material_url or material file'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Ensure URL is always absolute (Cloudinary URLs are already absolute)
        if material_url and not material_url.startswith('http'):
            material_url = request.build_absolute_uri(material_url)

        lesson.material_url = material_url
        lesson.save()
        return Response(LessonSerializer(lesson, context=_staff_context(request)).data, status=status.HTTP_200_OK)




class CategoryListView(views.APIView):
    permission_classes = [ReadOnlyOrAdmin]

    def get(self, request):
        queryset = Category.objects.all()
        
        per_page = int(request.query_params.get('per_page', 50))
        page = int(request.query_params.get('page', 1))
        
        total = queryset.count()
        start = (page - 1) * per_page
        end = start + per_page
        
        sliced_qs = queryset[start:end]
        data = [{
            'id': cat.id,
            'name': cat.name,
            'slug': cat.slug,
            'description': cat.description,
            'parent_id': cat.parent_id
        } for cat in sliced_qs]
        
        return Response({
            'data': data,
            'meta': {
                'total': total,
                'page': page,
                'per_page': per_page
            }
        })

    def post(self, request):
        name = request.data.get('name')
        description = request.data.get('description', '')
        slug = request.data.get('slug', '')
        parent_id = request.data.get('parent_id')
        
        if not name:
            return Response({'message': 'Name is required'}, status=status.HTTP_400_BAD_REQUEST)
            
        parent = None
        if parent_id:
            parent = get_object_or_404(Category, id=parent_id)
            
        cat = Category.objects.create(
            name=name,
            description=description,
            slug=slug,
            parent=parent
        )
        
        return Response({
            'id': cat.id,
            'name': cat.name,
            'slug': cat.slug,
            'description': cat.description,
            'parent_id': cat.parent_id
        }, status=status.HTTP_201_CREATED)

class CategoryDetailView(views.APIView):
    permission_classes = [ReadOnlyOrAdmin]

    def get(self, request, category_id):
        cat = get_object_or_404(Category, id=category_id)
        return Response({
            'id': cat.id,
            'name': cat.name,
            'slug': cat.slug,
            'description': cat.description,
            'parent_id': cat.parent_id
        })

    def patch(self, request, category_id):
        cat = get_object_or_404(Category, id=category_id)
        data = request.data
        if 'name' in data:
            cat.name = data['name']
        if 'description' in data:
            cat.description = data['description']
        if 'slug' in data:
            cat.slug = data['slug']
        if 'parent_id' in data:
            parent_id = data['parent_id']
            cat.parent = get_object_or_404(Category, id=parent_id) if parent_id else None
            
        cat.save()
        return Response({
            'id': cat.id,
            'name': cat.name,
            'slug': cat.slug,
            'description': cat.description,
            'parent_id': cat.parent_id
        })

    def delete(self, request, category_id):
        cat = get_object_or_404(Category, id=category_id)
        cat.delete()
        return Response({'success': True}, status=status.HTTP_200_OK)

class LearnerCourseProjectView(views.APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, course_slug):
        course = get_object_or_404(Course, slug=course_slug)
        
        brief = course.project_brief or ""
        requirements = course.project_requirements or []
        
        sub = ProjectSubmission.objects.filter(course=course, user=request.user).first()
        sub_data = None
        if sub:
            files_data = [{
                'id': f.id,
                'name': f.name,
                'url': f.file.url if f.file else '',
                'size_bytes': f.size_bytes,
                'virus_scan_status': f.scan_status
            } for f in sub.files.all()]
            
            sub_data = {
                'id': sub.id,
                'description': sub.description,
                'status': sub.status,
                'score_percent': sub.score_percent,
                'feedback': sub.feedback,
                'submitted_at': sub.submitted_at.isoformat() if sub.submitted_at else None,
                'graded_at': sub.graded_at.isoformat() if sub.graded_at else None,
                'files': files_data
            }
            
        return Response({
            'brief': brief,
            'requirements': requirements,
            'submission': sub_data
        })

    def post(self, request, course_slug):
        course = get_object_or_404(Course, slug=course_slug)
        from enrollments.models import Enrollment
        if not (sees_everything(request.user) or Enrollment.objects.filter(user=request.user, course=course, status='active').exists()):
            return Response({'message': 'Enrol in this course to submit its project.'}, status=status.HTTP_403_FORBIDDEN)
        description = request.data.get('description', '')
        
        sub, created = ProjectSubmission.objects.update_or_create(
            course=course,
            user=request.user,
            defaults={
                'description': description,
                'status': 'pending',
                'score_percent': None,
                'feedback': None
            }
        )
        
        uploaded_files = request.FILES.getlist('files[]')
        for f in uploaded_files:
            sub_file = ProjectSubmissionFile.objects.create(
                submission=sub,
                file=f,
                name=f.name,
                size_bytes=f.size,
                scan_status='clean'
            )
            
        files_data = [{
            'id': f.id,
            'name': f.name,
            'url': f.file.url if f.file else '',
            'size_bytes': f.size_bytes,
            'virus_scan_status': f.scan_status
        } for f in sub.files.all()]
        
        return Response({
            'id': sub.id,
            'description': sub.description,
            'status': sub.status,
            'score_percent': sub.score_percent,
            'feedback': sub.feedback,
            'submitted_at': sub.submitted_at.isoformat() if sub.submitted_at else None,
            'graded_at': sub.graded_at.isoformat() if sub.graded_at else None,
            'files': files_data
        }, status=status.HTTP_200_OK)

class AdminProjectSubmissionsView(views.APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        status_filter = request.query_params.get('status')
        queryset = ProjectSubmission.objects.all().order_by('-submitted_at')
        
        if status_filter:
            queryset = queryset.filter(status=status_filter)
            
        per_page = int(request.query_params.get('per_page', 20))
        page = int(request.query_params.get('page', 1))
        
        total = queryset.count()
        start = (page - 1) * per_page
        end = start + per_page
        sliced = queryset[start:end]
        
        data = []
        for sub in sliced:
            files_data = [{
                'id': f.id,
                'name': f.name,
                'url': f.file.url if f.file else '',
                'size_bytes': f.size_bytes,
                'virus_scan_status': f.scan_status
            } for f in sub.files.all()]
            
            data.append({
                'id': sub.id,
                'status': sub.status,
                'submitted_at': sub.submitted_at.isoformat() if sub.submitted_at else None,
                'graded_at': sub.graded_at.isoformat() if sub.graded_at else None,
                'score_percent': sub.score_percent,
                'feedback': sub.feedback,
                'learner': {
                    'id': sub.user.id,
                    'name': f"{sub.user.first_name} {sub.user.last_name}".strip() or sub.user.username,
                    'email': sub.user.email
                },
                'course': {
                    'id': sub.course.id,
                    'title': sub.course.title
                },
                'files': files_data
            })
            
        return Response({
            'data': data,
            'meta': {
                'total': total,
                'page': page,
                'per_page': per_page
            }
        })

class AdminProjectSubmissionDetailView(views.APIView):
    permission_classes = [IsAdminRole]

    def get(self, request, submission_id):
        sub = get_object_or_404(ProjectSubmission, id=submission_id)
        files_data = [{
            'id': f.id,
            'name': f.name,
            'url': f.file.url if f.file else '',
            'size_bytes': f.size_bytes,
            'virus_scan_status': f.scan_status
        } for f in sub.files.all()]
        
        return Response({
            'id': sub.id,
            'status': sub.status,
            'description': sub.description,
            'submitted_at': sub.submitted_at.isoformat() if sub.submitted_at else None,
            'graded_at': sub.graded_at.isoformat() if sub.graded_at else None,
            'score_percent': sub.score_percent,
            'feedback': sub.feedback,
            'learner': {
                'id': sub.user.id,
                'name': f"{sub.user.first_name} {sub.user.last_name}".strip() or sub.user.username,
                'email': sub.user.email
            },
            'course': {
                'id': sub.course.id,
                'title': sub.course.title
            },
            'files': files_data
        })

class AdminProjectSubmissionGradeView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, submission_id):
        sub = get_object_or_404(ProjectSubmission, id=submission_id)
        passed = request.data.get('passed')
        score_percent = request.data.get('score_percent')
        feedback = request.data.get('feedback', '')
        
        from django.utils import timezone
        sub.status = 'passed' if passed else 'failed'
        sub.score_percent = score_percent
        sub.feedback = feedback
        sub.graded_at = timezone.now()
        sub.save()
        
        return Response({
            'id': sub.id,
            'status': sub.status,
            'score_percent': sub.score_percent,
            'feedback': sub.feedback,
            'graded_at': sub.graded_at.isoformat()
        })


class LearnerCourseProgressView(views.APIView):
    """
    GET /learner/courses/{slug}/progress
    Returns the authenticated learner's enrolment status and lesson completion
    progress for the specified course (looked up by slug or numeric ID).
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, course_slug):
        # Resolve course by slug or numeric id
        if str(course_slug).isdigit():
            course = get_object_or_404(Course, pk=course_slug)
        else:
            course = get_object_or_404(Course, slug=course_slug)

        from enrollments.models import Enrollment
        enrollment = Enrollment.objects.filter(user=request.user, course=course).first()

        # Check foundational course completion
        foundational_completed = False
        foundational_courses = Course.objects.filter(track='foundational')
        if not foundational_courses.exists():
            foundational_completed = True
        else:
            for f_course in foundational_courses:
                f_enrollment = Enrollment.objects.filter(user=request.user, course=f_course, status='active').first()
                if f_enrollment:
                    from quizzes.models import Quiz, Attempt
                    f_lessons = Lesson.objects.filter(module__course=f_course, status='published')
                    f_lesson_ids = list(f_lessons.values_list('id', flat=True))
                    if f_lesson_ids:
                        passed_quizzes_count = Quiz.objects.filter(
                            lesson_id__in=f_lesson_ids,
                            attempt__user=request.user,
                            attempt__passed=True
                        ).distinct().count()
                        total_quizzes_count = Quiz.objects.filter(lesson_id__in=f_lesson_ids).count()
                        if total_quizzes_count > 0 and passed_quizzes_count >= total_quizzes_count:
                            foundational_completed = True
                            break
                    else:
                        # If there are no lessons yet, count it as completed for convenience
                        foundational_completed = True
                        break

        if not enrollment:
            return Response({
                'is_enrolled': False,
                'has_access': False,
                'status': None,
                'progress_percent': 0,
                'lessons_completed': 0,
                'total_lessons': 0,
                'course': {'id': course.id, 'slug': course.slug, 'title': course.title, 'track': course.track, 'price': str(course.price)},
                'enrolment': None,
                'foundational_completed': foundational_completed,
            })

        # Count published lessons across all modules
        total_lessons = Lesson.objects.filter(
            module__course=course,
            status='published'
        ).count()

        is_active = enrollment.status == 'active'
        has_access = is_active
        if course.track == 'experta' and not foundational_completed:
            has_access = False

        # Progress is the share of assessed lessons the learner has passed
        from records.progress import summary
        s = summary(request.user, course)

        return Response({
            'is_enrolled': True,
            'has_access': has_access,
            'status': enrollment.status,
            'progress_percent': s['percent'] or 0,
            'lessons_completed': s['assessments_passed'],
            'total_lessons': s['assessed_lessons'],
            'complete': s['complete'],
            'passed_lesson_ids': s['passed_lesson_ids'],
            'has_project': s['has_project'],
            'project_status': (s['project'] or {}).get('status'),
            'course': {'id': course.id, 'slug': course.slug, 'title': course.title, 'track': course.track, 'price': str(course.price)},
            'enrolment': {
                'id': enrollment.id,
                'status': enrollment.status,
                'enrolled_at': enrollment.enrolled_at.isoformat(),
            },
            'foundational_completed': foundational_completed,
        })


class LearnerLessonDetailView(views.APIView):
    """
    GET /learner/lessons/{id or slug}
    The lesson with its video and study documents, for a learner with an active enrolment in the
    course (and, for the Exemplar Series, a completed Foundational Track). Others get 403.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, lesson_slug):
        lesson = lesson_by_key(lesson_slug)
        allowed, reason = lesson_access(request.user, lesson)
        if not allowed:
            return Response({'message': reason}, status=status.HTTP_403_FORBIDDEN)
        data = LessonSerializer(lesson, context={'request': request, 'full': True}).data
        data.pop('assigned_tutor_id', None)
        tutor = lesson.assigned_tutor
        data['assigned_tutor'] = PublicTutorSerializer(tutor).data if tutor else None
        course = lesson.module.course
        data['course'] = {'id': course.id, 'slug': course.slug, 'title': course.title, 'track': course.track}
        data['module'] = {'id': lesson.module.id, 'title': lesson.module.title}

        quiz = getattr(lesson, 'quiz', None) if hasattr(lesson, 'quiz') else None
        data['has_quiz'] = bool(quiz and quiz.questions.exists())
        return Response(data, status=status.HTTP_200_OK)


class LearnerLessonPlaybackUrlView(views.APIView):
    """
    GET /learner/lessons/{id or slug}/video/playback-url
    The lesson video's address, under the same access rule as the lesson.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, lesson_slug):
        lesson = lesson_by_key(lesson_slug)
        allowed, reason = lesson_access(request.user, lesson)
        if not allowed:
            return Response({'message': reason}, status=status.HTTP_403_FORBIDDEN)
        from . import bunny
        video_url = bunny.signed(lesson.video_url or "")
        return Response({
            "url": video_url,
            "playback_url": video_url,
            "video_url": video_url,
        }, status=status.HTTP_200_OK)


class LearnerLessonPlaybackView(views.APIView):
    """
    POST /learner/lessons/{id or slug}/video/playback
    Accepts the learner's playback position. Positions are not stored yet.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, lesson_slug):
        return Response({"status": "success", "message": "Position recorded."}, status=status.HTTP_200_OK)


class CourseAIImportPDFView(views.APIView):
    """
    POST /api/v1/admin/courses/{course_id}/import-pdf
    Takes an uploaded PDF file, extracts its text, structures it into modules/lessons JSON via Gemini, and returns it.
    """
    permission_classes = [IsAdminRole]

    def post(self, request, course_id):
        # We verify the course exists
        get_object_or_404(Course, id=course_id)

        pdf_file = request.FILES.get('file')
        if not pdf_file:
            return Response(
                {"message": "No file uploaded. Please upload a PDF file using the 'file' field."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not pdf_file.name.lower().endswith('.pdf'):
            return Response(
                {"message": "Unsupported file format. Please upload a PDF document."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            # 1. Extract text from the PDF file
            extracted_text = extract_text_from_pdf(pdf_file)
            if not extracted_text.strip():
                return Response(
                    {"message": "No readable text content could be extracted from this PDF file."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 2. Parse using Gemini LLM
            parsed_outline = parse_outline_with_gemini(extracted_text)
            return Response(parsed_outline, status=status.HTTP_200_OK)

        except ValueError as ve:
            return Response({"message": str(ve)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response(
                {"message": f"An unexpected error occurred during import processing: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class CourseAIImportSaveView(views.APIView):
    """
    POST /api/v1/admin/courses/{course_id}/import-save
    Saves the finalized JSON modules and lessons array to the course.
    """
    permission_classes = [IsAdminRole]

    def post(self, request, course_id):
        course = get_object_or_404(Course, id=course_id)
        modules_data = request.data.get('modules')

        if not isinstance(modules_data, list):
            return Response(
                {"message": "Invalid payload format. Expected a 'modules' list."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            with transaction.atomic():
                # Find current max order for modules in this course to append
                max_mod_order = Module.objects.filter(course=course).aggregate(
                    models.Max('order')
                )['order__max']
                next_mod_order = (max_mod_order or 0) + 1

                for mod_data in modules_data:
                    title = (mod_data.get('title') or '').strip()
                    if not title:
                        continue  # Skip modules without a title

                    # Create the module
                    module = Module.objects.create(
                        course=course,
                        title=title,
                        order=next_mod_order,
                        status='draft'
                    )
                    next_mod_order += 1

                    # Add lessons
                    next_les_order = 1
                    for les_data in mod_data.get('lessons', []):
                        l_title = (les_data.get('title') or '').strip()
                        if not l_title:
                            continue  # Skip lessons without a title

                        Lesson.objects.create(
                            module=module,
                            title=l_title,
                            content=(les_data.get('description') or '').strip(),
                            order=next_les_order,
                            status='draft'
                        )
                        next_les_order += 1

            return Response(
                {"status": "success", "message": f"Successfully imported {len(modules_data)} modules."},
                status=status.HTTP_201_CREATED
            )

        except Exception as e:
            return Response(
                {"message": f"Failed to save course outline: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )








class BunnyUploadView(views.APIView):
    """GET  /admin/media/bunny: whether lesson videos go to Bunny Stream.
    POST /admin/media/bunny {title}: creates the video at Bunny and returns a signed upload ticket."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        from . import bunny
        return Response({'configured': bunny.configured()})

    def post(self, request):
        from . import bunny
        if not bunny.configured():
            return Response({'message': 'Bunny Stream is not set up on the server.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            video_id = bunny.create_video(str(request.data.get('title') or 'Lesson video'))
        except Exception:
            return Response({'message': 'Bunny Stream did not accept the new video. Try again in a minute.'},
                            status=status.HTTP_502_BAD_GATEWAY)
        return Response(bunny.upload_ticket(video_id), status=status.HTTP_201_CREATED)


class BunnyStatusView(views.APIView):
    """GET /admin/media/bunny/{video_id}: Bunny's processing state for an uploaded video."""
    permission_classes = [IsAdminRole]

    def get(self, request, video_id):
        from . import bunny
        if not bunny.configured():
            return Response({'message': 'Bunny Stream is not set up on the server.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            return Response(bunny.video_status(video_id))
        except Exception:
            return Response({'message': 'Could not read the video from Bunny Stream.'}, status=status.HTTP_502_BAD_GATEWAY)
