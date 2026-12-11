"""Chat nhóm + đăng ký thông báo đẩy.
PocketBase: chat_rooms, chat_room_members, chat_join_requests, group_chat_messages, push_subscriptions.
"""

from django.conf import settings
from django.db import models

from apps.companies.models import TenantModel

User = settings.AUTH_USER_MODEL


class ChatRoom(TenantModel):
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    is_default = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta(TenantModel.Meta):
        ordering = ("-is_default", "name")
        verbose_name = "Phòng chat"


class ChatRoomMember(TenantModel):
    room = models.ForeignKey(ChatRoom, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")

    class Meta:
        constraints = [
            *TenantModel.Meta.constraints,
            models.UniqueConstraint(fields=("room", "user"), name="uniq_chat_member"),
        ]


class ChatJoinRequest(TenantModel):
    room = models.ForeignKey(ChatRoom, on_delete=models.CASCADE, related_name="join_requests")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    status = models.CharField(
        max_length=20, choices=[("pending", "Chờ"), ("approved", "Đồng ý"), ("rejected", "Từ chối")], default="pending"
    )
    handled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)


class ChatMessage(TenantModel):
    room = models.ForeignKey(ChatRoom, on_delete=models.CASCADE, related_name="messages")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    content = models.TextField()

    class Meta(TenantModel.Meta):
        ordering = ("created_at",)
        indexes = [models.Index(fields=("room", "created_at"))]


class PushSubscription(TenantModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.TextField()
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    platform = models.CharField(max_length=50, blank=True)
    user_agent = models.TextField(blank=True)
    enabled = models.BooleanField(default=True)
    last_seen = models.DateTimeField(null=True, blank=True)
