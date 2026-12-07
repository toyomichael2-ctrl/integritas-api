from django.urls import path
from .public import ContactView, DonationStartView, DonationVerifyView
from .views import HeroVideoView, CloudinarySignatureView, CloudinaryUploadProxyView

urlpatterns = [
    path('hero-video', HeroVideoView.as_view(), name='hero_video'),
    path('contact', ContactView.as_view(), name='site_contact'),
    path('donations', DonationStartView.as_view(), name='donation_start'),
    path('donations/<str:reference>', DonationVerifyView.as_view(), name='donation_verify'),
    path('cloudinary-signature', CloudinarySignatureView.as_view(), name='cloudinary_signature'),
    path('cloudinary-upload', CloudinaryUploadProxyView.as_view(), name='cloudinary_upload'),
]
