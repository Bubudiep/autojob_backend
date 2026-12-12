from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .models import Company, CompanyFile
from .storage import ensure_company_dirs

BRANDING_FIELDS = ("logo", "avatar", "background")


@receiver(post_save, sender=Company)
def create_company_folder(sender, instance: Company, created: bool, raw=False, **kwargs):
    if created and not raw:
        ensure_company_dirs(instance.code)


@receiver(pre_save, sender=Company)
def remove_replaced_branding(sender, instance: Company, raw=False, **kwargs):
    """Thay logo / ảnh nền → xoá file cũ khỏi đĩa để không tốn dung lượng."""
    if raw or not instance.pk:
        return
    old = Company.objects.filter(pk=instance.pk).only(*BRANDING_FIELDS).first()
    if old is None:
        return
    for name in BRANDING_FIELDS:
        old_file, new_file = getattr(old, name), getattr(instance, name)
        if old_file and old_file.name != (new_file.name if new_file else ""):
            old_file.delete(save=False)


@receiver(post_delete, sender=CompanyFile)
def delete_file_from_disk(sender, instance: CompanyFile, **kwargs):
    # Xoá vào mục "Đã xoá" (apps/trash) → giữ file tới khi xoá vĩnh viễn
    if instance.file and not getattr(instance, "_trash_keep_file", False):
        instance.file.delete(save=False)
