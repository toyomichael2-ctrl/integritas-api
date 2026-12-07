from . import bunny
from rest_framework import serializers
from .models import Course, Module, Lesson
from .access import MEDIA_FIELDS
from authentication.serializers import UserSerializer
from authentication.models import User


class PublicTutorSerializer(serializers.ModelSerializer):
    """What the public catalogue shows of a lesson's tutor: name and public profile only."""
    name = serializers.SerializerMethodField()
    avatar_url = serializers.SerializerMethodField()
    bio = serializers.SerializerMethodField()
    job_title = serializers.SerializerMethodField()
    organisation = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'name', 'first_name', 'last_name', 'avatar_url', 'bio', 'job_title', 'organisation']

    def _profile(self, obj):
        return getattr(obj, 'profile', None)

    def get_name(self, obj):
        return f"{obj.first_name} {obj.last_name}".strip() or obj.username

    def get_avatar_url(self, obj):
        p = self._profile(obj)
        return p.avatar_url if p else None

    def get_bio(self, obj):
        p = self._profile(obj)
        return p.bio if p else None

    def get_job_title(self, obj):
        p = self._profile(obj)
        return p.job_title if p else None

    def get_organisation(self, obj):
        p = self._profile(obj)
        return p.organisation if p else None


def _full(serializer):
    """Staff and management views pass full=True; the public catalogue does not."""
    return bool(serializer.context.get('full'))


class LessonSerializer(serializers.ModelSerializer):
    assigned_tutor = UserSerializer(read_only=True)
    assigned_tutor_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source='assigned_tutor',
        required=False,
        allow_null=True
    )

    class Meta:
        model = Lesson
        fields = [
            'id', 'title', 'slug', 'content', 'video_url', 'material_url',
            'additional_videos', 'additional_materials', 'order',
            'status', 'assigned_tutor', 'assigned_tutor_id'
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data.get('video_url'):
            data['video_url'] = bunny.signed(data['video_url'])
        if not _full(self):
            # Lesson media reach learners only through the enrolment-checked learner endpoints
            for field in MEDIA_FIELDS:
                data.pop(field, None)
            data['assigned_tutor'] = PublicTutorSerializer(instance.assigned_tutor).data if instance.assigned_tutor else None
            data.pop('assigned_tutor_id', None)
        return data


class ModuleSerializer(serializers.ModelSerializer):
    lessons = serializers.SerializerMethodField()

    class Meta:
        model = Module
        fields = ['id', 'title', 'order', 'status', 'lessons']

    def get_lessons(self, obj):
        lessons = obj.lessons.all()
        if not _full(self):
            lessons = lessons.filter(status='published')
        return LessonSerializer(lessons, many=True, context=self.context).data


class CourseSerializer(serializers.ModelSerializer):
    modules = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = [
            'id', 'title', 'slug', 'description', 'summary', 'track',
            'level', 'language', 'price', 'currency', 'duration_minutes',
            'thumbnail_url', 'video_url', 'status', 'instructor', 'project_brief', 'modules'
        ]

    def get_modules(self, obj):
        # Modules have no publish control in the admin, so a module shows whenever its course does;
        # publishing is decided per course and per lesson.
        modules = obj.modules.all().order_by('order')
        return ModuleSerializer(modules, many=True, context=self.context).data

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data.get('video_url'):
            data['video_url'] = bunny.signed(data['video_url'])
        if not _full(self):
            # An Exemplar class's video is the paid content itself
            data.pop('video_url', None)
        return data

    def to_internal_value(self, data):
        # Map frontend's 'type'/'track' to backend's 'track' ('expert' -> 'experta')
        track_val = data.get('track') or data.get('type')
        if track_val:
            data = data.copy()
            if track_val == 'expert':
                data['track'] = 'experta'
            else:
                data['track'] = track_val
        return super().to_internal_value(data)
