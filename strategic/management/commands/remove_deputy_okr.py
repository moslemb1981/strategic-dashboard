# -*- coding: utf-8 -*-
"""حذف اهداف OKR سطح معاونت (دیگر استفاده نمی‌شوند).

اجرا بدون --apply فقط گزارش می‌دهد. با --apply ابتدا از اهداف معاونت و نتایج کلیدی‌شان فایل پشتیبان JSON
در پوشه‌ی backups ساخته و بعد آن‌ها را پاک می‌کند. اهداف مدیریت و شرکت دست نمی‌خورند و درصد کارت معاونت‌ها
(که از مدیریت‌های زیرمجموعه ساخته می‌شود) تغییر نمی‌کند.

    python manage.py remove_deputy_okr            # فقط گزارش
    python manage.py remove_deputy_okr --apply    # پشتیبان + حذف
"""
import json
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from strategic.models import OKRObjective


class Command(BaseCommand):
    help = "حذف اهداف OKR سطح معاونت (با پشتیبان JSON)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="واقعاً پشتیبان بگیر و حذف کن")

    def handle(self, *args, **opts):
        qs = (OKRObjective.objects.filter(level="deputy").select_related("org_unit", "parent")
              .prefetch_related("key_results__kpi_links").order_by("org_unit__order", "order", "code"))
        objs = list(qs)
        n_kr = sum(o.key_results.count() for o in objs)
        self.stdout.write(f"اهداف سطح معاونت: {len(objs)} (با {n_kr} نتیجه کلیدی)")
        for o in objs:
            self.stdout.write(f"  {o.code} | {o.org_unit.name if o.org_unit else '-'} | {o.title[:70]}")
        if not objs:
            self.stdout.write("چیزی برای حذف نیست.")
            return
        if not opts["apply"]:
            self.stdout.write("بدون تغییر. برای حذف با پشتیبان: --apply")
            return
        data = []
        for o in objs:
            data.append({
                "code": o.code, "title": o.title, "unit": o.org_unit.name if o.org_unit else "",
                "weight": o.scorecard_weight, "parent": o.parent.code if o.parent else (o.parent_text or ""),
                "krs": [{
                    "code": k.code, "title": k.title, "weight": k.weight,
                    "kpis": [{"kpi": l.kpi_code, "weight": l.weight, "lower_is_better": l.lower_is_better} for l in k.kpi_links.all()],
                } for k in o.key_results.all()],
            })
        bdir = Path(settings.BASE_DIR) / "backups"
        bdir.mkdir(exist_ok=True)
        fp = bdir / f"deputy_okr_before_{datetime.now():%Y%m%d_%H%M%S}.json"
        fp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        with transaction.atomic():
            qs_del = OKRObjective.objects.filter(level="deputy")
            n = qs_del.count()
            qs_del.delete()
        self.stdout.write(self.style.SUCCESS(f"{n} هدف سطح معاونت حذف شد. پشتیبان: {fp}"))
