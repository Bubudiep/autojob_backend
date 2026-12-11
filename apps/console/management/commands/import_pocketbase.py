import json
import shutil
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.companies.models import Company
from apps.companies.storage import company_root
from apps.console.pocketbase_import import PocketBaseImporter


class Command(BaseCommand):
    help = (
        "Nhập dữ liệu từ thư mục backup PocketBase (records/ + files/) vào 1 công ty. "
        "Chạy lặp lại được; dùng --dry-run để chỉ kiểm tra."
    )

    def add_arguments(self, parser):
        parser.add_argument("backup_dir", help="Thư mục backup, vd ../newJob/backups/jobconnect-to-hl-...")
        parser.add_argument("--company-code", required=True, help="Mã công ty đích (tạo mới nếu chưa có)")
        parser.add_argument("--company-name", help="Tên công ty khi tạo mới")
        parser.add_argument(
            "--temp-password",
            help="Mật khẩu tạm cho tài khoản nhập mới (bắt đổi khi đăng nhập). Bỏ trống = chưa đăng nhập được.",
        )
        parser.add_argument("--dry-run", action="store_true", help="Chạy thử, không ghi DB / không copy file")
        parser.add_argument("--report", help="Ghi báo cáo JSON ra file")

    def handle(self, *args, **opts):
        root = Path(opts["backup_dir"]).resolve()
        if not (root / "records").is_dir():
            raise CommandError(f"Không thấy thư mục records/ trong {root}")

        code = opts["company_code"].strip().lower()
        dry = opts["dry_run"]
        with transaction.atomic():
            company = Company.objects.filter(code=code).first()
            new_company = company is None
            if new_company:
                company = Company.objects.create(code=code, name=opts["company_name"] or code.upper())
                self.stdout.write(f"{'(dry-run) ' if dry else ''}Tạo công ty {company}")
            importer = PocketBaseImporter(root, company, opts.get("temp_password"), dry, self.stdout)
            result = importer.run()
            if dry:
                transaction.set_rollback(True)
        if dry and new_company:
            shutil.rmtree(company_root(code), ignore_errors=True)

        self.stdout.write(f"\n{'Bảng':<28}{'Nguồn':>7}{'Tạo':>7}{'Cập nhật':>10}{'Bỏ qua':>8}")
        for name, st in sorted(result["stats"].items()):
            self.stdout.write(f"{name:<28}{st['source']:>7}{st['created']:>7}{st['updated']:>10}{st['skipped']:>8}")
        if result["skipped_collections"]:
            self.stdout.write(f"\nKhông nhập (game / giải trí): {', '.join(result['skipped_collections'])}")
        if result["warnings"]:
            self.stdout.write(self.style.WARNING(f"\n{len(result['warnings'])} cảnh báo:"))
            for w in result["warnings"][:50]:
                self.stdout.write(f"  - {w}")
            if len(result["warnings"]) > 50:
                self.stdout.write(f"  ... và {len(result['warnings']) - 50} cảnh báo khác (xem --report)")
        if opts.get("report"):
            Path(opts["report"]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            self.stdout.write(f"\nĐã ghi báo cáo: {opts['report']}")
        self.stdout.write(self.style.SUCCESS("\nDRY-RUN: không ghi gì." if opts["dry_run"] else "\nĐã nhập xong."))
