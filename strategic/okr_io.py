# -*- coding: utf-8 -*-
"""ورود/خروج اکسل OKR — مشترک بین دستور import_okr و دکمه‌های صفحه OKR.

قالب فایل: دو شیت «OKR شرکت» و «OKR مدیریت‌ها». ستون‌ها: ۱ کد، ۲ واحد، ۳ شرح هدف/نتیجه کلیدی، ۴ کد شاخص،
۵ واحد اندازه‌گیری، ۶ جهت بهبود (↓ کمتر بهتر)، ۷ وزن (هدف در ردیف هدف؛ نتیجه کلیدی در ردیف KR)، ۸ هدف، ۹ عملکرد،
۱۰ پیشرفت، ۱۱ وزن شاخص در KR. شاخص دوم به بعد هر KR در ردیف جدا با کد «<کد KR>/۲» می‌آید.
فایل‌های قدیمی (با ستون «هدف بالادستی» و شیت «OKR معاونت‌ها») هم خوانده می‌شوند؛ شیت معاونت‌ها نادیده گرفته می‌شود."""
import re

from django.db import transaction

from .models import CompanyKPI, OKRKeyResult, OKRKeyResultKPI, OKRObjective, OperationalKPI, OrgUnit

SHEETS = (("OKR شرکت", "company"), ("OKR مدیریت‌ها", "management"))
KR_RE = re.compile(r"-K\d+$")
LINK_RE = re.compile(r"-K\d+/\d+$")  # ردیف‌های شاخص دوم به بعد یک KR
HEAD = ["کد", "واحد", "شرح هدف (Objective) / نتیجه‌ی کلیدی (KR)", "کد شاخص",
        "واحد اندازه‌گیری", "جهت بهبود", "وزن", "هدف ۱۴۰۵ (سیستم)", "عملکرد ۱۴۰۵ (سیستم)", "٪ پیشرفت", "وزن شاخص در KR"]


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").replace("‌", " ").replace("ي", "ی").replace("ك", "ک")).strip()


def _w(v):
    try:
        return max(0, min(int(float(v)), 100))
    except (TypeError, ValueError):
        return 100


class OKRImportError(Exception):
    pass


def import_workbook(wb, keep=False, dry_run=False):
    for n, _ in SHEETS:
        if n not in wb.sheetnames:
            raise OKRImportError(f"شیت «{n}» در فایل نیست.")
    op = {k.code: k for k in OperationalKPI.objects.all()}
    macro = {k.code: k for k in CompanyKPI.objects.all()}
    units = {_norm(u.name): u for u in OrgUnit.objects.all()}

    def unit_of(name):
        u = units.get(_norm(name))
        if not u:
            u = OrgUnit.objects.create(
                name=str(name).strip(), kind="ceo_direct" if "مستقل" in str(name) else "deputy", order=len(units))
            units[_norm(name)] = u
        return u

    stats = {"obj": 0, "kr": 0, "nokpi": 0}
    with transaction.atomic():
        # وزن کارنامه‌ی اهداف با حذف و ساخت دوباره از بین نرود (به‌کمک کد هدف)
        kept_w = dict(OKRObjective.objects.exclude(scorecard_weight=None).values_list("code", "scorecard_weight"))
        if not keep:
            OKRObjective.objects.all().delete()
        made = {}
        for sheet, level in SHEETS:
            ws = wb[sheet]
            old_fmt = "بالادست" in str(ws.cell(row=4, column=4).value or "")  # فایل قدیمی با ستون هدف بالادستی
            has_w = str(ws.cell(row=4, column=8 if old_fmt else 7).value or "").strip() == "وزن"
            grp, cur, cur_kr, order = None, None, None, 0
            for r in ws.iter_rows(min_row=5, values_only=True):
                if not old_fmt:  # به چیدمان داخلی (با ستون چهارم) برگردان تا بقیه‌ی کد یکسان بماند
                    r = tuple(r[:3]) + (None,) + tuple(r[3:])
                if r[0] and all(x is None for x in r[1:]):
                    grp = str(r[0])
                    continue
                if not r[0]:
                    continue
                code = str(r[0]).strip()
                if LINK_RE.search(code):  # شاخص دوم به بعد همان KR قبلی
                    if cur_kr is None:
                        continue
                    kc = str(r[4]).strip() if r[4] not in (None, "—", "") else None
                    k_op = op.get(kc)
                    k_macro = macro.get(kc) if kc and not k_op else None
                    if k_op or k_macro:
                        OKRKeyResultKPI.objects.create(
                            key_result=cur_kr, operational_kpi=k_op, company_kpi=k_macro,
                            lower_is_better="↓" in str(r[6] or ""),
                            weight=_w(r[11]) if len(r) > 11 and r[11] is not None else (_w(r[7]) if has_w and len(r) > 7 and r[7] is not None else 100),
                            order=cur_kr.kpi_links.count() + 1)
                        cur_kr.sync_legacy()
                    continue
                if KR_RE.search(code):
                    if cur is None:
                        continue
                    kc = str(r[4]).strip() if r[4] not in (None, "—", "") else None
                    k_op = op.get(kc)
                    k_macro = macro.get(kc) if kc and not k_op else None
                    cur_kr = OKRKeyResult.objects.create(
                        objective=cur, code=code, title=str(r[2]).strip(), operational_kpi=k_op, company_kpi=k_macro,
                        lower_is_better="↓" in str(r[6] or ""), weight=_w(r[7]) if has_w and len(r) > 7 and r[7] is not None else 100,
                        order=cur.key_results.count() + 1)
                    if k_op or k_macro:
                        OKRKeyResultKPI.objects.create(
                            key_result=cur_kr, operational_kpi=k_op, company_kpi=k_macro,
                            lower_is_better=cur_kr.lower_is_better,
                            weight=_w(r[11]) if len(r) > 11 and r[11] is not None else 100, order=1)
                    stats["kr"] += 1
                    if not (k_op or k_macro):
                        stats["nokpi"] += 1
                    continue
                order += 1
                unit, mgmt = None, ""
                if level == "deputy":
                    unit = unit_of(r[1])
                elif level == "management":
                    mgmt = str(r[1]).strip()
                    unit = unit_of((grp or "").split("|")[-1].strip())
                if OKRObjective.objects.filter(code=code).exists():
                    raise OKRImportError(f"کد هدف «{code}» تکراری است (برای افزودن بدون پاک‌کردن، کدها باید تازه باشند).")
                cur = OKRObjective.objects.create(
                    level=level, code=code, title=re.sub(r"^هدف:\s*", "", str(r[2])).strip(),
                    org_unit=unit, management=mgmt, order=order,
                    scorecard_weight=(_w(r[7]) if has_w and len(r) > 7 and r[7] not in (None, "") else None))
                made[code] = cur
                stats["obj"] += 1
        for code_, ob_ in made.items():
            if code_ in kept_w and ob_.scorecard_weight is None:
                ob_.scorecard_weight = kept_w[code_]
                ob_.save(update_fields=["scorecard_weight"])
        if dry_run:
            transaction.set_rollback(True)
    return stats


def export_workbook():
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    ofill = PatternFill(start_color="DCE6F1", end_color="DCE6F1", fill_type="solid")
    widths = [12, 26, 60, 12, 14, 12, 8, 14, 14, 10, 12]
    for sheet, level in SHEETS:
        ws = wb.create_sheet(sheet)
        ws.sheet_view.rightToLeft = True
        ws.cell(row=1, column=1, value=sheet).font = Font(bold=True, size=14)
        for c, h in enumerate(HEAD, 1):
            cell = ws.cell(row=4, column=c, value=h)
            cell.fill, cell.font = fill, Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for i, wd in enumerate(widths, 1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = wd
        row, last_grp = 5, None
        qs = (OKRObjective.objects.filter(level=level).select_related("org_unit")
              .prefetch_related("key_results__kpi_links__operational_kpi", "key_results__kpi_links__company_kpi",
                                "key_results__operational_kpi", "key_results__company_kpi")
              .order_by("org_unit__kind", "org_unit__order", "management", "order", "code"))
        for o in qs:
            if level == "management":
                grp = f"{o.management}   |   {o.org_unit.name if o.org_unit else ''}"
            else:
                grp = None
            if grp and grp != last_grp:
                ws.cell(row=row, column=1, value=grp).font = Font(bold=True)
                row += 1
                last_grp = grp
            unit_txt = o.management if level == "management" else (o.org_unit.name if o.org_unit else "شرکت")
            vals = [o.code, unit_txt, "هدف: " + o.title, None, None, None, o.scorecard_weight]
            for c, v in enumerate(vals, 1):
                cell = ws.cell(row=row, column=c, value=v)
                cell.fill, cell.font = ofill, Font(bold=True)
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            for c in range(4, 12):
                ws.cell(row=row, column=c).fill = ofill
            row += 1
            for kr in o.key_results.all():
                ls = [l for l in kr.links if l.kpi] or [None]
                for i, l in enumerate(ls):
                    k = l.kpi if l else None
                    kcode = (kr.code if i == 0 else f"{kr.code}/{i + 1}")
                    if i == 0:
                        vals = [kcode, unit_txt, kr.title, (l.kpi_code if l else "—"), (k.unit if k else ""),
                                "↓ کاهشی" if (l and l.lower_is_better) else "↑ افزایشی", kr.weight,
                                (l.target if l else None), (l.actual if l else None), kr.pct, (l.weight if l else None)]
                    else:
                        vals = [kcode, unit_txt, "", l.kpi_code, (k.unit if k else ""),
                                "↓ کاهشی" if l.lower_is_better else "↑ افزایشی", None, l.target, l.actual, l.pct, l.weight]
                    for c, v in enumerate(vals, 1):
                        cell = ws.cell(row=row, column=c, value=v)
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
                    row += 1
        ws.freeze_panes = "A5"
    return wb
