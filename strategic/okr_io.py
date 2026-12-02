# -*- coding: utf-8 -*-
"""ورود/خروج اکسل OKR — مشترک بین دستور import_okr و دکمه‌های صفحه OKR.

قالب فایل: دو شیت «OKR شرکت» و «OKR مدیریت‌ها». سه نوع ردیف:
  • ردیف هدف (OBJ)  : کد مثل M01-1
  • ردیف نتیجه‌ی کلیدی (KR) : کد مثل M01-1-K1
  • ردیف شاخصِ هر KR : کد مثل M01-1-K1/1 ، M01-1-K1/2 ، ...
ستون‌ها: ۱ کد، ۲ واحد، ۳ شرح، ۴ وزن (وزنِ همان ردیف در میان هم‌ردیف‌هایش)،
۵ کلمه اول، ۶ مقدار اول، ۷ کلمه دوم، ۸ مقدار دوم، ۹ واحد مقدار (فقط ردیف KR؛ متن نمایشی «از … به …»)،
۱۰ کد شاخص، ۱۱ واحد اندازه‌گیری، ۱۲ جهت بهبود، ۱۳ هدف، ۱۴ عملکرد، ۱۵ ٪ پیشرفت (ردیف شاخص).
در شیت مدیریت‌ها، ردیف عنوان هر مدیریت وزن مدیریت در معاونت را در ستون ۴ دارد.
فایل‌های قدیمی (۱۱ ستونی، با/بدون «هدف بالادستی») هم خوانده می‌شوند؛ شیت معاونت‌ها نادیده گرفته می‌شود."""
import re

from django.db import transaction

from .models import CompanyKPI, Management, OKRKeyResult, OKRKeyResultKPI, OKRObjective, OperationalKPI, OrgUnit

SHEETS = (("OKR شرکت", "company"), ("OKR مدیریت‌ها", "management"))
KR_RE = re.compile(r"-K\d+$")
LINK_RE = re.compile(r"-K\d+/\d+$")  # ردیف‌های شاخصِ یک KR
HEAD = ["کد", "واحد", "شرح (هدف / نتیجه‌ی کلیدی / شاخص)", "وزن",
        "کلمه اول (پیش‌فرض: از)", "مقدار اول", "کلمه دوم (پیش‌فرض: به)", "مقدار دوم", "واحد مقدار",
        "کد شاخص", "واحد اندازه‌گیری", "جهت بهبود", "هدف ۱۴۰۵ (سیستم)", "عملکرد ۱۴۰۵ (سیستم)", "٪ پیشرفت"]
NOTE = ("ردیف KR: وزن و ستون‌های «کلمه/مقدار/واحد مقدار» را پر کنید (متن «از … به …» ته عنوان KR). "
        "زیر هر KR، ردیف شاخص‌ها می‌آید (کد مثل K1/1 و K1/2). ستون‌های هدف/عملکرد/پیشرفت را سیستم پر می‌کند.")


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").replace("‌", " ").replace("ي", "ی").replace("ك", "ک")).strip()


def _w(v):
    try:
        return max(0, min(int(float(v)), 100))
    except (TypeError, ValueError):
        return 100


def _txt(v):
    """مقدار سلول را به متن تبدیل می‌کند (۴۰٫۰ → «40»)."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


class OKRImportError(Exception):
    pass


def _rows_v3(ws):
    """ردیف‌های قالب جدید را به دیکشنری یکسان تبدیل می‌کند."""
    for r in ws.iter_rows(min_row=5, values_only=True):
        r = tuple(r) + (None,) * (15 - len(r))
        yield dict(raw=r, code=r[0], unit=r[1], title=r[2], weight=r[3], w1=_txt(r[4]), v1=_txt(r[5]), w2=_txt(r[6]),
                   v2=_txt(r[7]), fu=_txt(r[8]), kc=r[9], lower="↓" in str(r[11] or ""), inline=False,
                   group=bool(r[0] and r[2] in (None, "") and r[1] in (None, "")))


def _rows_legacy(ws, old_fmt, has_w):
    """قالب قدیمی (۱۱ ستونی) → همان دیکشنری. KR قدیمی شاخص اولش را در همان ردیف دارد (inline)."""
    for r in ws.iter_rows(min_row=5, values_only=True):
        r = tuple(r) + (None,) * (13 - len(r))
        if not old_fmt:  # به چیدمان داخلی (با ستون چهارم) برگردان
            r = tuple(r[:3]) + (None,) + tuple(r[3:])
        yield dict(raw=r, code=r[0], unit=r[1], title=r[2], weight=(r[7] if has_w else None), w1="", v1="", w2="", v2="",
                   fu="", kc=r[4], lower="↓" in str(r[6] or ""), inline=True, iw=(r[11] if len(r) > 11 else None),
                   group=bool(r[0] and all(x is None for x in r[1:])))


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

    def find_kpi(kc):
        kc = str(kc).strip() if kc not in (None, "—", "") else None
        k_op = op.get(kc)
        return k_op, (macro.get(kc) if kc and not k_op else None)

    stats = {"obj": 0, "kr": 0, "nokpi": 0, "mgmt_w": 0}
    with transaction.atomic():
        # وزن کارنامه‌ی اهداف با حذف و ساخت دوباره از بین نرود (به‌کمک کد هدف)
        kept_w = dict(OKRObjective.objects.exclude(scorecard_weight=None).values_list("code", "scorecard_weight"))
        if not keep:
            OKRObjective.objects.all().delete()
        made, mg_weights, krs_made = {}, [], []
        for sheet, level in SHEETS:
            ws = wb[sheet]
            h4, h5 = str(ws.cell(row=4, column=4).value or ""), str(ws.cell(row=4, column=5).value or "")
            v3 = h4.strip() == "وزن" and h5.strip().startswith("کلمه")
            old_fmt = (not v3) and "بالادست" in h4
            has_w = (not v3) and str(ws.cell(row=4, column=8 if old_fmt else 7).value or "").strip() == "وزن"
            rows = _rows_v3(ws) if v3 else _rows_legacy(ws, old_fmt, has_w)
            grp, cur, cur_kr, order = None, None, None, 0
            for x in rows:
                if x["group"]:
                    grp = str(x["code"])
                    if v3 and level == "management" and x["raw"][3] not in (None, ""):
                        mg_weights.append((grp, _w(x["raw"][3])))
                    continue
                if not x["code"]:
                    continue
                code = str(x["code"]).strip()
                if LINK_RE.search(code):  # ردیف شاخص
                    if cur_kr is None:
                        continue
                    k_op, k_macro = find_kpi(x["kc"])
                    if k_op or k_macro:
                        iw = x["weight"] if v3 else x.get("iw")
                        OKRKeyResultKPI.objects.create(
                            key_result=cur_kr, operational_kpi=k_op, company_kpi=k_macro, lower_is_better=x["lower"],
                            weight=_w(iw) if iw is not None else 100, order=cur_kr.kpi_links.count() + 1)
                        cur_kr.sync_legacy()
                    continue
                if KR_RE.search(code):
                    if cur is None:
                        continue
                    k_op, k_macro = find_kpi(x["kc"]) if x["inline"] else (None, None)
                    cur_kr = OKRKeyResult.objects.create(
                        objective=cur, code=code, title=str(x["title"] or "").strip(), operational_kpi=k_op,
                        company_kpi=k_macro, lower_is_better=x["lower"],
                        weight=_w(x["weight"]) if x["weight"] is not None else 100,
                        order=cur.key_results.count() + 1,
                        ft_w1=x["w1"][:30], ft_v1=x["v1"][:60], ft_w2=x["w2"][:30], ft_v2=x["v2"][:60], ft_unit=x["fu"][:40])
                    if x["inline"] and (k_op or k_macro):
                        OKRKeyResultKPI.objects.create(
                            key_result=cur_kr, operational_kpi=k_op, company_kpi=k_macro,
                            lower_is_better=cur_kr.lower_is_better,
                            weight=_w(x.get("iw")) if x.get("iw") is not None else 100, order=1)
                    krs_made.append(cur_kr)
                    stats["kr"] += 1
                    continue
                order += 1
                unit, mgmt = None, ""
                if level == "deputy":
                    unit = unit_of(x["unit"])
                elif level == "management":
                    mgmt = str(x["unit"]).strip()
                    unit = unit_of((grp or "").split("|")[-1].strip())
                if OKRObjective.objects.filter(code=code).exists():
                    raise OKRImportError(f"کد هدف «{code}» تکراری است (برای افزودن بدون پاک‌کردن، کدها باید تازه باشند).")
                cur = OKRObjective.objects.create(
                    level=level, code=code, title=re.sub(r"^هدف:\s*", "", str(x["title"] or "")).strip(),
                    org_unit=unit, management=mgmt, order=order,
                    scorecard_weight=(_w(x["weight"]) if x["weight"] not in (None, "") else None))
                made[code] = cur
                stats["obj"] += 1
        for code_, ob_ in made.items():
            if code_ in kept_w and ob_.scorecard_weight is None:
                ob_.scorecard_weight = kept_w[code_]
                ob_.save(update_fields=["scorecard_weight"])
        stats["nokpi"] = sum(1 for kr in krs_made if not kr.kpi_links.exists() and not (kr.operational_kpi_id or kr.company_kpi_id))
        # وزن مدیریت‌ها در معاونت (ردیف عنوان هر مدیریت در شیت مدیریت‌ها)
        for g, w in mg_weights:
            name, _, unit_name = [p.strip() for p in g.partition("|")]
            u = units.get(_norm(unit_name))
            if u:
                stats["mgmt_w"] += Management.objects.filter(org_unit=u, name=name).update(scorecard_weight=w)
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
    kfill = PatternFill(start_color="F4F1E8", end_color="F4F1E8", fill_type="solid")
    gfill = PatternFill(start_color="EDEDED", end_color="EDEDED", fill_type="solid")
    widths = [14, 26, 60, 8, 12, 10, 12, 10, 12, 12, 14, 12, 14, 14, 10]
    ncol = len(HEAD)
    mg_w = {(m.org_unit_id, m.name): m.scorecard_weight for m in Management.objects.all()}
    for sheet, level in SHEETS:
        ws = wb.create_sheet(sheet)
        ws.sheet_view.rightToLeft = True
        ws.cell(row=1, column=1, value=sheet).font = Font(bold=True, size=14)
        ws.cell(row=2, column=1, value=NOTE).font = Font(italic=True, size=9, color="666666")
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

        def put(vals, fl=None, bold=False):
            nonlocal row
            for c in range(1, ncol + 1):
                v = vals[c - 1] if c <= len(vals) else None
                cell = ws.cell(row=row, column=c, value=v)
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if fl:
                    cell.fill = fl
                if bold:
                    cell.font = Font(bold=True)
            row += 1

        for o in qs:
            if level == "management":
                grp = f"{o.management}   |   {o.org_unit.name if o.org_unit else ''}"
            else:
                grp = None
            if grp and grp != last_grp:
                put([grp, None, None, mg_w.get((o.org_unit_id, o.management))], gfill, True)
                last_grp = grp
            unit_txt = o.management if level == "management" else (o.org_unit.name if o.org_unit else "شرکت")
            put([o.code, unit_txt, "هدف: " + o.title, o.scorecard_weight], ofill, True)
            for kr in o.key_results.all():
                put([kr.code, unit_txt, kr.title, kr.weight, kr.ft_w1 or None, kr.ft_v1 or None, kr.ft_w2 or None,
                     kr.ft_v2 or None, kr.ft_unit or None, None, None, None, None, None, kr.pct], kfill, True)
                for i, l in enumerate([l for l in kr.links if l.kpi], 1):
                    k = l.kpi
                    put([f"{kr.code}/{i}", unit_txt, l.kpi_title, l.weight, None, None, None, None, None, l.kpi_code,
                         k.unit or "", "↓ کاهشی" if l.lower_is_better else "↑ افزایشی", l.target, l.actual, l.pct])
        ws.freeze_panes = "A5"
    return wb
