import logging
import re
import io
import os
import uuid
import math
import json
import requests
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.db.models import Q, Count

import jdatetime
from .jalali_utils import jalali_str_to_gregorian, gregorian_to_jalali_str

from .models import (
    OKRObjective,
    Study, Initiative, Risk, SWOTItem, BusinessCanvasItem, TOWSStrategy, StrategicObjective, Competitor, PestelFactor,
    BusinessUnit, StrategyTheme, PorterForce, OrgIdentity, OrgValue, QualityPolicyPoint, McKinsey7S,
    ValueChainActivity, Stakeholder, CrossImpactFactor, CrossImpactLink, Scenario, ScenarioAxes,
    CompanyObjective, CompanyKPI, Document, StrategicKPI, LegalRequirement, EnvironmentalFactor,
    ScenarioHighlight, OperationalKPI, ScenarioResponseStrategy, RawIdentifiedFactor, AuditFinding,
    ExchangeRate, LegalTradeRequirement, VehicleMarketStat, EVTrend, CustomerSatisfactionBenchmark,
    SupplierCondition, InterestInflationRate, LaborMarketStat, DomesticRawMaterial,
    VehicleLoanRate, VehiclePartsTradeStat, StrategicElectronicPart, MarketIntelReport,
    ObjectiveKPIWeight, ObjectiveOperationalKPIWeight, OperationalKPITrendPoint,
    FunctionalStrategy, OrgUnit, KPIAnalysisReport, KPIAnalysisRow,
)
from .forms import (
    StudyForm, InitiativeForm, RiskForm, SWOTItemForm, TOWSStrategyForm, StrategicObjectiveForm,
    CompetitorForm, PestelFactorForm, StrategyThemeForm, PorterForceForm, McKinsey7SForm, ValueChainActivityForm,
    StakeholderForm, CrossImpactFactorForm, ScenarioForm, ScenarioAxesForm, CompanyObjectiveForm, CompanyKPIForm, DocumentForm,
    StrategicKPIForm, LegalRequirementForm, EnvironmentalFactorForm, OperationalKPIForm, ScenarioResponseStrategyForm,
    RawIdentifiedFactorForm, AuditFindingForm,
    ExchangeRateForm, LegalTradeRequirementForm, VehicleMarketStatForm, EVTrendForm, CustomerSatisfactionBenchmarkForm,
    SupplierConditionForm, InterestInflationRateForm, LaborMarketStatForm, DomesticRawMaterialForm,
    VehicleLoanRateForm, VehiclePartsTradeStatForm, StrategicElectronicPartForm, MarketIntelReportForm,
    FunctionalStrategyForm,
    clean_number_string,
)

logger = logging.getLogger("strategic")


def _has_perm(request, perm):
    """Checks a Django model permission (e.g. 'strategic.add_study').
    Superusers always pass. On failure, flashes a message the user sees."""
    if request.user.has_perm(perm):
        return True
    messages.error(request, "شما اجازه انجام این عملیات را ندارید. برای دسترسی ویرایش با مدیر سیستم هماهنگ کنید.")
    logger.warning("PERMISSION DENIED: user=%s perm=%s", request.user, perm)
    return False


def is_section_public(key):
    """آیا این بخش برای کاربر مهمان (بدون ورود) قابل مشاهده است؟
    اگر مدیر هنوز برای این بخش تنظیمی ثبت نکرده باشد، پیش‌فرض «عمومی» است —
    یعنی رفتار فعلی سامانه (همه‌چیز بدون ورود قابل دیدن) دست‌نخورده می‌ماند
    تا مدیر صراحتاً از پنل «دسترسی عمومی بخش‌ها» یک بخش را قفل کند."""
    from strategic.models import SectionVisibility
    row = SectionVisibility.objects.filter(key=key).only("is_public").first()
    return True if row is None else row.is_public


def user_can_view_section(user, section_key):
    """آیا این کاربر اجازه‌ی دیدن صفحه‌ی این بخش را دارد؟
    - بخش عمومی (قفل‌نشده): همه.  - مدیر کل: همیشه.
    - بخش قفل‌شده برای عموم: کاربر واردشده فقط با مجوز «مشاهده» یا هر مجوز ثبت/ویرایش/حذف همان بخش.
    - صفحه‌هایی که مجوز مدل ندارند (مثل خانه و نقشه حرارتی): مثل قبل برای هر کاربر واردشده باز است."""
    from strategic.permission_sections import SECTIONS, permission_key_for_page
    if not user.is_authenticated:
        return is_section_public(section_key)
    if user.is_superuser or is_section_public(section_key):
        return True
    perm_key = permission_key_for_page(section_key)
    if perm_key is None:
        return True
    first = SECTIONS[perm_key][1][0].lower()
    return any(user.has_perm(f"strategic.{p}_{first}") for p in ("view", "add", "change", "delete"))


def guest_gate(section_key):
    """دکوریتور: اگر بخش قفل باشد و کاربر وارد نشده باشد، به صفحه ورود می‌فرستد
    (با پارامتر next تا بعد از ورود به همین صفحه برگردد). کاربر واردشده همیشه
    عبور می‌کند — این دکوریتور فقط برای کاربر مهمان محدودیت ایجاد می‌کند."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated and not is_section_public(section_key):
                from django.contrib.auth.views import redirect_to_login
                return redirect_to_login(request.get_full_path(), login_url=reverse("strategic:login"))
            if request.user.is_authenticated and not user_can_view_section(request.user, section_key):
                messages.error(request, "شما به این بخش (که برای عموم قفل شده) دسترسی مشاهده ندارید. از مدیر سامانه بخواهید دسترسی «مشاهده» را به شما بدهد.")
                return redirect("strategic:home")
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def _scoped_business_units(request):
    """فهرست کسب‌وکارهایی که کاربر فعلی مجاز به دیدن آن‌هاست — برای بخش‌های
    دارای محدودیت کسب‌وکار (SWOT، نقشه استراتژیک، پروژه‌های تحول).
    ادمین کامل یا کاربر بدون کسب‌وکار اختصاصی، همه را می‌بیند."""
    all_units = list(BusinessUnit.objects.all())
    user = request.user
    if not user.is_authenticated or user.is_superuser:
        return all_units
    profile = getattr(user, "profile", None)
    if profile and profile.business_unit_id:
        return [b for b in all_units if b.pk == profile.business_unit_id]
    return all_units


def _log_action(request, action, label):
    logger.info("%s: user=%s item=%r", action, request.user, label)


def _swot_code_map():
    """کد S1/W1/O1/T1 هیچ‌جا توی دیتابیس ذخیره نمی‌شه — دقیقاً همون‌طور که توی خود صفحه‌ی
    SWOT لحظه‌ای ساخته می‌شه (ترتیب هر دسته داخل هر کسب‌وکار، بر اساس -weight, created_at)،
    این تابع عیناً همون منطق رو تکرار می‌کنه تا کدها همه‌جای سامانه با صفحه‌ی SWOT یکی باشن."""
    code_map, counters = {}, {}
    items = SWOTItem.objects.all().order_by("business_unit_id", "category", "-weight", "created_at")
    for si in items:
        key = (si.business_unit_id, si.category)
        counters[key] = counters.get(key, 0) + 1
        code_map[si.pk] = f"{si.category.upper()}{counters[key]}"
    return code_map


def _pct_color_hex(pct):
    if pct is None:
        return "#9aa1ab"
    if pct < 80:
        return "#B0413E"
    if pct < 90:
        return "#C97A2B"
    return "#3E7A52"


def _objective_support_kpis(o):
    """شاخص‌های پشتیبان یک کارت: شاخص‌های عملیاتیِ استراتژی‌های وظیفه‌ای وصل‌شده به آن
    (بدون تکرار). خروجی: لیستی از (شاخص، مدیریت‌های مرتبط)."""
    seen = {}
    for fs in o.functional_strategies.all():
        for k in fs.linked_operational_kpis.all():
            seen.setdefault(k.pk, [k, []])
            if fs.management not in seen[k.pk][1]:
                seen[k.pk][1].append(fs.management)
    return [(k, m) for k, m in seen.values()]


# درصد کارت = میانگین وزن‌دار «شاخص‌های کلان وصل‌شده به کارت» و «شاخص‌های پشتیبان» (عملیاتیِ
# استراتژی‌های وظیفه‌ایِ وصل‌شده به کارت). شاخص‌های عملیاتیِ قدیمیِ مستقیمِ کارت دیگر در محاسبه
# نیستند. اگر کارتی هیچ شاخص کلان و پشتیبانی نداشته باشد، بدون درصد می‌ماند.
CARD_STATUS_USE_SUPPORT_KPIS = True


def _objective_op_kpis_for_status(o):
    """شاخص‌های عملیاتی مؤثر در درصد کارت: شاخص‌های پشتیبان (به توضیح بالا نگاه کنید)."""
    if CARD_STATUS_USE_SUPPORT_KPIS:
        return [k for k, _ in _objective_support_kpis(o)]
    return list(o.linked_operational_kpis.all())


STATUS_LABEL_FA = {"on": "در مسیر", "watch": "نیازمند پیگیری", "risk": "در معرض ریسک"}


def _objective_status_tooltip_parts(o, pct, kpi_weight_map, opkpi_weight_map):
    """اجزای هاور برای خط وضعیت هر کارت: شفاف‌سازی اینکه عدد نهایی از کجا اومده —
    تک‌تک شاخص‌های وصل‌شده با درصد تحقق و وزنشون، به‌علاوه جمع‌بندی نهایی.
    خروجی به‌صورت اجزای جدا (بدون کاراکتر ● روی هر خط) برگردونده می‌شه تا هم برای
    هاور متنی ساده‌ی نسخه‌ی چاپی، هم برای هاور تعاملی صفحه‌ی زنده قابل استفاده باشه."""
    items = []
    for k in o.linked_kpis.all():
        v = k.manual_progress_value
        w = kpi_weight_map.get((o.pk, k.pk), 100)
        pct_txt = f"{v}٪" if v is not None else "—"
        items.append(f"{k.code} — {k.name} — تحقق: {pct_txt} — وزن: {w}")
    for k in _objective_op_kpis_for_status(o):
        v = k.manual_progress_value
        w = opkpi_weight_map.get((o.pk, k.pk), 100)
        pct_txt = f"{v}٪" if v is not None else "—"
        items.append(f"{k.code} — {k.title} — تحقق: {pct_txt} — وزن: {w}")
    if not items:
        return {"text": "هنوز هیچ شاخصی به این کارت وصل نشده است.", "label": "", "items": [], "footer": ""}
    footer = f"میانگین وزن‌دار نهایی: {pct}٪" if pct is not None else "میانگین وزن‌دار نهایی: —"
    return {"text": "", "label": "شاخص‌های وصل‌شده به این کارت", "items": items, "footer": footer}


def _objective_status_tooltip_flat(parts):
    """نسخه‌ی تخت (تک‌رشته‌ای) هاور بالا — برای نماهای چاپی که تعامل JS ندارن و
    از title بومی مرورگر استفاده می‌کنن."""
    if parts["text"]:
        return parts["text"]
    lines = [f"● {t}" for t in parts["items"]]
    return parts["label"] + ":\n" + "\n".join(lines) + "\n\n" + parts["footer"]


def _attach_computed_objective_status(objectives):
    """به هر هدف توی این لیست، وضعیت وزن‌دار محاسبه‌شده (درصد/وضعیت/رنگ/برچسب/هاور) رو اضافه می‌کنه.
    برای اینکه توی همه‌ی نماهای نقشه‌ی استراتژیک (خود صفحه + خروجی‌های چاپی) یکسان باشه."""
    kpi_weight_map = {(w.objective_id, w.kpi_id): w.weight for w in ObjectiveKPIWeight.objects.filter(objective__in=objectives)}
    opkpi_weight_map = {(w.objective_id, w.kpi_id): w.weight for w in ObjectiveOperationalKPIWeight.objects.filter(objective__in=objectives)}
    for o in objectives:
        pct, status = _objective_weighted_pct_status(o, kpi_weight_map, opkpi_weight_map)
        o.computed_pct = pct
        o.computed_status = status
        o.computed_status_color = _pct_color_hex(pct)
        o.computed_status_label = STATUS_LABEL_FA.get(status, "")
        tip_parts = _objective_status_tooltip_parts(o, pct, kpi_weight_map, opkpi_weight_map)
        o.computed_status_tooltip = _objective_status_tooltip_flat(tip_parts)
        o.computed_status_tip_text = tip_parts["text"]
        o.computed_status_tip_label = tip_parts["label"]
        o.computed_status_tip_items = tip_parts["items"]
        o.computed_status_tip_footer = tip_parts["footer"]


def _objective_weighted_pct_status(o, kpi_weight_map, opkpi_weight_map):
    """میانگین وزن‌دار درصد تحقق شاخص‌های کلان+عملیاتی وصل‌شده به یک هدف را حساب می‌کند
    (هر شاخص طبق وزنی که برای همین کارت دارد در میانگین سهیم می‌شود) و وضعیت متناظرش رو
    برمی‌گردونه. این تابع مرکزی، هم توی صفحه‌ی خانه (برای وضعیت اهداف استراتژیک) و هم توی
    خود نقشه‌ی استراتژیک (برای وضعیت هر کارت) استفاده می‌شه تا دو جا هیچ‌وقت با هم فرق نکنن.
    اگر هدف هیچ شاخص معتبری نداشته باشه، (None, None) برمی‌گردونه."""
    weighted_sum = 0.0
    weight_total = 0.0
    for k in o.linked_kpis.all():
        v = k.manual_progress_value
        if v is None:
            continue
        w = kpi_weight_map.get((o.pk, k.pk), 100)
        weighted_sum += v * w
        weight_total += w
    for k in _objective_op_kpis_for_status(o):
        v = k.manual_progress_value
        if v is None:
            continue
        w = opkpi_weight_map.get((o.pk, k.pk), 100)
        weighted_sum += v * w
        weight_total += w
    if weight_total <= 0:
        return None, None
    avg = weighted_sum / weight_total
    if avg >= 90:
        status = "on"
    elif avg >= 80:
        status = "watch"
    else:
        status = "risk"
    return round(avg), status


@guest_gate('home')
def home(request):
    objectives = list(StrategicObjective.objects.all().prefetch_related("linked_kpis", "linked_operational_kpis", "functional_strategies__linked_operational_kpis"))

    kpi_weight_map = {(w.objective_id, w.kpi_id): w.weight for w in ObjectiveKPIWeight.objects.all()}
    opkpi_weight_map = {(w.objective_id, w.kpi_id): w.weight for w in ObjectiveOperationalKPIWeight.objects.all()}

    def _objective_status(o):
        _, status = _objective_weighted_pct_status(o, kpi_weight_map, opkpi_weight_map)
        return status

    objectives_with_status = [(o, _objective_status(o)) for o in objectives]
    scored_objectives = [(o, s) for o, s in objectives_with_status if s is not None]
    obj_total = len(scored_objectives)
    obj_total_all = len(objectives)
    obj_score = 0
    if obj_total:
        weight = {"on": 1, "watch": 0.5, "risk": 0}
        obj_score = round(sum(weight.get(s, 0) for _, s in scored_objectives) / obj_total * 100)

    initiatives = list(Initiative.objects.all())
    init_total = len(initiatives)
    init_behind = sum(1 for i in initiatives if i.status == "needs_attention")
    init_on_track = init_total - init_behind
    init_avg_progress = round(sum(i.progress for i in initiatives) / init_total) if init_total else 0

    studies = list(Study.objects.all())
    study_total = len(studies)
    study_done = sum(1 for s in studies if s.status == "done")
    study_pct = round(study_done / study_total * 100) if study_total else 0

    risks = list(Risk.objects.all())
    risk_total = len(risks)
    risk_high = sum(1 for r in risks if r.zone in ("high", "crit"))
    risk_pct = round(risk_high / risk_total * 100) if risk_total else 0

    # فید فعالیت‌های اخیر — از هر ۷ مدل، آخرین رکوردها را ترکیب می‌کند
    # برای کاربر بدون‌لاگین، موارد ریسک و SWOT (حساس) از فید حذف می‌شوند
    activity = []
    for s in Study.objects.order_by("-created_at")[:5]:
        activity.append({"icon": "fa-book", "text": f"مطالعه «{s.title}» ثبت شد", "tag": "کتابخانه مطالعات", "dt": s.created_at})
    for i in Initiative.objects.order_by("-created_at")[:5]:
        activity.append({"icon": "fa-route", "text": f"ابتکار «{i.title}» ثبت شد", "tag": "نقشه راه", "dt": i.created_at})
    if request.user.is_authenticated:
        for r in Risk.objects.order_by("-created_at")[:5]:
            activity.append({"icon": "fa-triangle-exclamation", "text": f"ریسک «{r.title}» ثبت شد", "tag": "نقشه ریسک", "dt": r.created_at})
    for o in StrategicObjective.objects.order_by("-created_at")[:5]:
        activity.append({"icon": "fa-map", "text": f"هدف «{o.code} — {o.title}» ثبت شد", "tag": "نقشه استراتژیک", "dt": o.created_at})
    if request.user.is_authenticated:
        for it in SWOTItem.objects.order_by("-created_at")[:5]:
            activity.append({"icon": "fa-table-cells", "text": f"مورد SWOT «{it.text}» ثبت شد", "tag": "SWOT", "dt": it.created_at})
    for c in Competitor.objects.order_by("-created_at")[:5]:
        activity.append({"icon": "fa-chart-line", "text": f"بازیگر «{c.name}» ثبت شد", "tag": "هوش رقابتی", "dt": c.created_at})
    for f in PestelFactor.objects.order_by("-created_at")[:5]:
        activity.append({"icon": "fa-earth-americas", "text": f"عامل «{f.text}» ثبت شد", "tag": "PESTEL", "dt": f.created_at})

    activity.sort(key=lambda a: a["dt"], reverse=True)
    activity = activity[:6]

    swot_count = SWOTItem.objects.count()
    org_value_count = OrgValue.objects.count()
    quality_policy_count = QualityPolicyPoint.objects.count()
    org_identity = OrgIdentity.objects.first()
    vision_count = 1 if (org_identity and org_identity.vision) else 0
    mission_count = 1 if (org_identity and org_identity.mission) else 0

    home_kpis_qs = [
        k for k in CompanyKPI.objects.exclude(target_1405="").exclude(actual_1405="")
        if k.progress_pct_1405 is not None
    ]
    home_kpis_total = len(home_kpis_qs)
    home_kpis = home_kpis_qs[:8]
    scenario_total = Scenario.objects.count()
    pestel_count = PestelFactor.objects.count()
    cross_impact_count = CrossImpactFactor.objects.count()
    company_objective_count = CompanyObjective.objects.count()
    company_kpi_count = CompanyKPI.objects.count()
    legal_requirement_count = LegalRequirement.objects.count()
    environmental_factor_count = EnvironmentalFactor.objects.count()
    stakeholder_count = Stakeholder.objects.count()
    porter_count = PorterForce.objects.count()
    mckinsey7s_count = McKinsey7S.objects.count()
    value_chain_count = ValueChainActivity.objects.count()
    tows_count = TOWSStrategy.objects.count()
    operational_kpi_count = OperationalKPI.objects.count()

    swot_breakdown = {c: SWOTItem.objects.filter(category=c).count() for c in ["s", "w", "o", "t"]}
    persp_breakdown = {p: StrategicObjective.objects.filter(perspective=p).count() for p in ["financial", "customer", "process", "learning"]}

    obj_status_breakdown = {s: sum(1 for _, st in scored_objectives if st == s) for s in ["on", "watch", "risk"]}
    obj_status_pct = {
        k: (round(v / obj_total * 100) if obj_total else 0) for k, v in obj_status_breakdown.items()
    }
    init_status_breakdown = {
        "running": sum(1 for i in initiatives if i.status == "in_progress"),
        "planned": sum(1 for i in initiatives if i.status == "deviation"),
        "done": sum(1 for i in initiatives if i.status == "done"),
    }
    init_status_pct = {
        k: (round(v / init_total * 100) if init_total else 0) for k, v in init_status_breakdown.items()
    }

    total_records = (
        legal_requirement_count + stakeholder_count + environmental_factor_count + pestel_count + porter_count
        + mckinsey7s_count + value_chain_count + cross_impact_count + scenario_total + swot_count
        + org_value_count + quality_policy_count + obj_total_all + init_total + risk_total
        + company_objective_count + company_kpi_count
    )

    return render(request, "strategic/home.html", {
        "active_page": "home",
        "obj_score": obj_score, "obj_total": obj_total,
        "obj_status_breakdown": obj_status_breakdown, "obj_status_pct": obj_status_pct,
        "init_total": init_total, "init_on_track": init_on_track, "init_behind": init_behind, "init_avg_progress": init_avg_progress,
        "init_status_breakdown": init_status_breakdown, "init_status_pct": init_status_pct,
        "study_total": study_total, "study_done": study_done, "study_pct": study_pct,
        "risk_total": risk_total, "risk_high": risk_high, "risk_pct": risk_pct,
        "competitor_count": Competitor.objects.count(),
        "pestel_count": pestel_count,
        "cross_impact_count": cross_impact_count,
        "scenario_selected": Scenario.objects.filter(is_selected=True).first(),
        "company_objective_count": company_objective_count,
        "company_kpi_count": company_kpi_count,
        "operational_kpi_count": operational_kpi_count,
        "document_count": Document.objects.count(),
        "legal_requirement_count": legal_requirement_count,
        "environmental_factor_count": environmental_factor_count,
        "stakeholder_count": stakeholder_count,
        "porter_count": porter_count,
        "mckinsey7s_count": mckinsey7s_count,
        "value_chain_count": value_chain_count,
        "swot_count": swot_count,
        "swot_breakdown": swot_breakdown,
        "tows_count": tows_count,
        "persp_breakdown": persp_breakdown,
        "org_value_count": org_value_count,
        "quality_policy_count": quality_policy_count,
        "vision_count": vision_count,
        "mission_count": mission_count,
        "home_kpis": home_kpis,
        "home_kpis_total": home_kpis_total,
        "scenario_total": scenario_total,
        "total_records": total_records,
        "activity": activity,
    })


# ---------------- Research library ----------------

@guest_gate('research')
def research(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_study" if obj_id else "strategic.add_study"
        if _has_perm(request, perm):
            instance = get_object_or_404(Study, pk=obj_id) if obj_id else None
            form = StudyForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE Study" if obj_id else "CREATE Study", str(form.instance))
                return redirect("strategic:research")
        else:
            form = StudyForm()
    else:
        form = StudyForm()

    studies = Study.objects.all()
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    if q:
        studies = studies.filter(title__icontains=q)
    if status:
        studies = studies.filter(status=status)

    return render(request, "strategic/research.html", {
        "active_page": "research", "studies": studies, "form": form, "q": q, "status": status,
    })


# ---------------- ذینفعان ----------------

@guest_gate('stakeholders')
def stakeholders(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_stakeholder" if obj_id else "strategic.add_stakeholder"
        if _has_perm(request, perm):
            instance = get_object_or_404(Stakeholder, pk=obj_id) if obj_id else None
            form = StakeholderForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE Stakeholder" if obj_id else "CREATE Stakeholder", str(form.instance))
                return redirect("strategic:stakeholders")
        else:
            form = StakeholderForm()
    else:
        form = StakeholderForm()

    items = Stakeholder.objects.all().prefetch_related("related_porters", "linked_pestel_factors", "swot_items__business_unit")
    q = request.GET.get("q", "").strip()
    dept = request.GET.get("dept", "").strip()
    if q:
        items = items.filter(
            Q(name__icontains=q) | Q(need__icontains=q) |
            Q(risk_text__icontains=q) | Q(opportunity_text__icontains=q)
        )
    if dept:
        items = items.filter(department=dept)

    all_items = list(Stakeholder.objects.all().prefetch_related("related_initiatives"))

    risk_scores_sorted = sorted((i.risk_score for i in all_items if i.risk_score), reverse=True)
    n_risk = max(1, round(len(risk_scores_sorted) * 0.2)) if risk_scores_sorted else 0
    top_risks = sorted(
        [i for i in all_items if i.risk_score],
        key=lambda i: i.risk_score, reverse=True,
    )[:n_risk]

    opp_scores_sorted = sorted((i.opportunity_score for i in all_items if i.opportunity_score), reverse=True)
    n_opp = max(1, round(len(opp_scores_sorted) * 0.2)) if opp_scores_sorted else 0
    top_opportunities = sorted(
        [i for i in all_items if i.opportunity_score],
        key=lambda i: i.opportunity_score, reverse=True,
    )[:n_opp]
    departments = sorted({i.department for i in all_items if i.department})

    total = len(all_items)
    internal_n = sum(1 for i in all_items if i.is_internal)
    external_n = sum(1 for i in all_items if i.is_external)
    with_need_n = sum(1 for i in all_items if i.need)
    with_risk_n = sum(1 for i in all_items if i.risk_text)
    with_opp_n = sum(1 for i in all_items if i.opportunity_text)
    critical_with_action_n = sum(
        1 for i in top_risks if i.action or i.related_initiatives.exists()
    )

    def pct(part, whole):
        return round(part / whole * 100) if whole else 0

    ie_sum = max(internal_n + external_n, 1)
    summary = {
        "total": total,
        "internal": internal_n, "external": external_n,
        "internal_pct": round(internal_n / ie_sum * 100), "external_pct": round(external_n / ie_sum * 100),
        "with_need": with_need_n, "with_need_pct": pct(with_need_n, total),
        "with_risk": with_risk_n, "with_risk_pct": pct(with_risk_n, total),
        "with_opportunity": with_opp_n, "with_opportunity_pct": pct(with_opp_n, total),
        "critical_total": len(top_risks),
        "critical_with_action": critical_with_action_n,
        "critical_with_action_pct": pct(critical_with_action_n, len(top_risks)),
    }

    return render(request, "strategic/stakeholders.html", {
        "active_page": "stakeholders", "items": items, "form": form, "q": q, "dept": dept,
        "departments": departments, "top_risks": top_risks, "top_opportunities": top_opportunities,
        "porter_forces": PorterForce.objects.all(), "summary": summary,
        "total_count": len(all_items),
    })


@login_required
def stakeholder_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_stakeholder"):
        obj = get_object_or_404(Stakeholder, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE Stakeholder", label)
    return redirect("strategic:stakeholders")


@login_required
def study_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_study"):
        _obj = get_object_or_404(Study, pk=pk)
        _label = str(_obj)
        _obj.delete()
        _log_action(request, "DELETE Study", _label)
    return redirect("strategic:research")


# ---------------- Roadmap / initiatives ----------------

@guest_gate('roadmap')
def roadmap(request):
    business_units = _scoped_business_units(request)
    group_mode = request.POST.get("group_mode") or request.GET.get("group_mode") or "bu"
    if group_mode not in ("bu", "division", "work_group"):
        group_mode = "bu"

    bu_id = request.POST.get("business_unit") or request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]

    allowed_bu_ids = [b.pk for b in business_units]
    scoped_initiatives_qs = Initiative.objects.filter(business_unit_id__in=allowed_bu_ids)

    group_field = {"division": "division", "work_group": "work_group"}.get(group_mode)
    group_tabs, current_group_key = [], None
    if group_field:
        distinct_values = sorted(set(
            v.strip() for v in scoped_initiatives_qs.exclude(**{group_field: ""}).values_list(group_field, flat=True) if v and v.strip()
        ))
        counts = {}
        for v in distinct_values:
            counts[v] = scoped_initiatives_qs.filter(**{group_field: v}).count()
        group_tabs = [{"key": v, "count": counts[v]} for v in distinct_values]
        current_group_key = request.POST.get("g") or request.GET.get("g") or (distinct_values[0] if distinct_values else None)

    bu_counts = {b.pk: Initiative.objects.filter(business_unit=b).count() for b in business_units}
    for b in business_units:
        b.init_count = bu_counts.get(b.pk, 0)

    type_filter = request.GET.get("item_type") or request.POST.get("item_type") or "all"
    if type_filter not in ("all", "project", "action"):
        type_filter = "all"

    view_mode = request.POST.get("view") or request.GET.get("view") or "card"
    if view_mode not in ("card", "list"):
        view_mode = "card"

    if request.method == "POST" and request.POST.get("form_kind", "initiative") == "initiative":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_initiative" if obj_id else "strategic.add_initiative"
        instance = get_object_or_404(Initiative, pk=obj_id) if obj_id else None
        if instance and instance.business_unit_id not in allowed_bu_ids:
            messages.error(request, "شما مجاز به ویرایش پروژه‌های این کسب‌وکار نیستید.")
            return redirect("strategic:roadmap")
        if _has_perm(request, perm):
            # نوع کسب‌وکار پروژه: از لیست کشویی فرم (و گرنه کسب‌وکار فعلی صفحه)
            sel_bid = request.POST.get("init_business_unit")
            sel_bu = next((b for b in business_units if str(b.pk) == str(sel_bid)), None) if sel_bid else None
            post_data = request.POST
            bu_changed = bool(instance and sel_bu and instance.business_unit_id != sel_bu.pk)
            if bu_changed:
                # اهداف نقشه و راهبرد TOWS مخصوص هر کسب‌وکارند؛ با تغییر کسب‌وکار پاک می‌شوند
                post_data = request.POST.copy()
                post_data.setlist("objectives", [])
                post_data.setlist("source_tows", [])
            form_bu = sel_bu or (instance.business_unit if instance and instance.business_unit_id else current_bu)
            form = InitiativeForm(post_data, instance=instance, business_unit=form_bu)
            if form.is_valid():
                obj = form.save(commit=False)
                if sel_bu:
                    obj.business_unit = sel_bu
                elif not obj_id and current_bu:
                    obj.business_unit = current_bu
                obj.save()
                form.save_m2m()
                _log_action(request, "UPDATE Initiative" if obj_id else "CREATE Initiative", str(obj))
                if bu_changed:
                    messages.warning(request, "کسب‌وکار پروژه تغییر کرد؛ اهداف نقشه و راهبرد TOWS آن پاک شد و باید در کسب‌وکار جدید دوباره انتخاب شود.")
                target_bu = obj.business_unit or current_bu
                params = f"?group_mode={group_mode}"
                params += f"&g={current_group_key}" if group_field and current_group_key else f"&bu={target_bu.pk}" if target_bu else ""
                params += f"&item_type={type_filter}&view={view_mode}"
                return redirect(reverse("strategic:roadmap") + params)
        else:
            form = InitiativeForm(business_unit=current_bu)
    else:
        form = InitiativeForm(business_unit=current_bu)

    base_prefetch = ("objectives", "source_kpi", "source_operational_kpi", "source_tows", "source_risk",
                      "source_tows__source_items", "linked_stakeholders")
    if group_field:
        initiatives_qs = (
            scoped_initiatives_qs.filter(**{group_field: current_group_key})
            .prefetch_related(*base_prefetch)
            if current_group_key else Initiative.objects.none()
        )
    else:
        initiatives_qs = (
            Initiative.objects.filter(business_unit=current_bu).prefetch_related(*base_prefetch)
            if current_bu else Initiative.objects.none()
        )
    if type_filter != "all":
        initiatives_qs = initiatives_qs.filter(item_type=type_filter)
    # پروژه‌ها همیشه قبل از اقدام‌ها نمایش داده می‌شوند (سپس بر اساس تاریخ شروع)
    initiatives = sorted(initiatives_qs, key=lambda i: (0 if i.item_type == "project" else 1, i.start_date))

    STATUS_ORDER = [
        ("deviation", "توقف", True),
        ("in_progress", "در حال اجرا", True),
        ("done", "تکمیل‌شده", True),
    ]
    status_groups = []
    for key, label, open_default in STATUS_ORDER:
        items = [i for i in initiatives if i.status == key]
        status_groups.append({
            "key": key, "label": label, "items": items, "count": len(items), "open_default": open_default,
        })

    return render(request, "strategic/roadmap.html", {
        "active_page": "roadmap", "initiatives": initiatives, "status_groups": status_groups, "form": form,
        "business_units": business_units, "current_bu": current_bu,
        "group_mode": group_mode, "group_tabs": group_tabs, "current_group_key": current_group_key, "bu_counts": bu_counts,
        "type_filter": type_filter, "view_mode": view_mode,
    })


@guest_gate('roadmap')
def roadmap_search(request):
    """جست‌وجوی سراسری پروژه/اقدام‌ها در همه‌ی کارگروه‌ها، معاونت‌ها و کسب‌وکارهای مجاز کاربر
    (جست‌وجوی داخل صفحه فقط روی موارد همان کارگروه/معاونت/کسب‌وکارِ باز است)."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    group_mode = request.GET.get("group_mode") or "bu"
    if group_mode not in ("bu", "division", "work_group"):
        group_mode = "bu"
    view_mode = request.GET.get("view") if request.GET.get("view") in ("card", "list") else "card"
    business_units = _scoped_business_units(request)
    allowed = [b.pk for b in business_units]

    def variants(t):
        t = t.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        return {t, t.replace("ی", "ي").replace("ک", "ك"), t.replace("ي", "ی").replace("ك", "ک")}

    cond = Q()
    for t in variants(q):
        for fld in ("title", "code", "owner", "division", "work_group"):
            lookup_key = fld + "__icontains"
            cond |= Q(**{lookup_key: t})
    from urllib.parse import quote
    qs = Initiative.objects.filter(business_unit_id__in=allowed).filter(cond).select_related("business_unit").order_by("business_unit__name", "code")[:40]
    results = []
    for i in qs:
        if group_mode == "bu" or not getattr(i, group_mode, "").strip():
            where = f"کسب‌وکار: {i.business_unit.name}"
            link = f"?group_mode=bu&bu={i.business_unit_id}"
        else:
            val = getattr(i, group_mode).strip()
            where = ("معاونت: " if group_mode == "division" else "کارگروه: ") + val
            link = f"?group_mode={group_mode}&g={quote(val)}"
        link += f"&item_type=all&view={view_mode}&sq={quote(i.code or i.title)}"
        results.append({
            "id": i.pk, "code": i.code, "title": i.title, "owner": i.owner, "where": where,
            "type": i.get_item_type_display(), "status": i.get_status_display(), "url": link,
        })
    return JsonResponse({"results": results})


_INITIATIVE_EXCEL_HEADERS = [
    "کد پروژه", "عنوان پروژه", "نوع (پروژه/اقدام)", "واحد مسئول", "کارگروه", "معاونت", "کسب‌وکار", "تاریخ شروع (شمسی)",
    "تاریخ پایان (شمسی)", "پیشرفت (٪)", "وضعیت", "مدیر پروژه",
]
_INITIATIVE_STATUS_LABEL_TO_KEY = {label: key for key, label in Initiative.STATUS_CHOICES}
_INITIATIVE_TYPE_LABEL_TO_KEY = {label: key for key, label in Initiative.TYPE_CHOICES}


@login_required
@login_required
def bsc_sync(request):
    if request.method != "POST" or not request.user.is_superuser:
        messages.error(request, "این عملیات مجاز نیست.")
        return redirect("strategic:roadmap")

    try:
        import pyodbc
    except ImportError:
        return render(request, "strategic/bsc_sync_report.html", {
            "connection_error": "کتابخانه‌ی pyodbc روی سرور نصب نیست.",
        })

    try:
        conn = pyodbc.connect(
            "DRIVER={ODBC Driver 17 for SQL Server};"
            "SERVER=localhost\\SQLEXPRESS;DATABASE=BSC;Trusted_Connection=yes;",
            timeout=10,
        )
    except Exception as e:
        return render(request, "strategic/bsc_sync_report.html", {
            "connection_error": str(e),
        })

    try:
        cursor = conn.cursor()
        updated, not_found = [], []
        initiatives = Initiative.objects.exclude(code__isnull=True).exclude(code="")

        for init in initiatives:
            cursor.execute("SELECT id FROM projects WHERE code = ?", init.code)
            row = cursor.fetchone()
            if not row:
                not_found.append({"code": init.code, "title": init.title})
                continue

            project_id = row[0]
            cursor.execute(
                "SELECT TOP 1 calced_val FROM project_values "
                "WHERE project_id = ? AND calced_val IS NOT NULL "
                "ORDER BY period_id DESC",
                project_id,
            )
            prow = cursor.fetchone()
            if not prow or prow[0] is None:
                not_found.append({"code": init.code, "title": init.title})
                continue

            new_progress = max(0, min(100, round(prow[0])))
            if init.progress != new_progress:
                init.progress = new_progress
                init.save(update_fields=["progress"])
            updated.append({"code": init.code, "title": init.title, "progress": new_progress})
    finally:
        conn.close()

    _log_action(request, "SYNC progress from BSC",
                f"{len(updated)} به‌روزشده، {len(not_found)} یافت‌نشده")

    return render(request, "strategic/bsc_sync_report.html", {
        "updated": updated,
        "not_found": not_found,
        "updated_count": len(updated),
        "not_found_count": len(not_found),
    })


def initiative_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:roadmap")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "پروژه‌های تحول"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_INITIATIVE_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for row_i, i in enumerate(Initiative.objects.all().select_related("business_unit"), start=2):
        values = [
            i.code, i.title, i.get_item_type_display(), i.owner, i.work_group, i.division,
            i.business_unit.name if i.business_unit else "",
            gregorian_to_jalali_str(i.start_date) if i.start_date else "",
            gregorian_to_jalali_str(i.end_date) if i.end_date else "",
            i.progress, i.get_status_display(), i.project_manager,
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [14, 34, 16, 20, 22, 22, 22, 14, 14, 10, 16, 20]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT Initiative Excel", f"{Initiative.objects.count()} ردیف")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="projeh-haye-tahavol.xlsx"'
    return response


def initiative_relationships_export(request):
    """خروجی اکسل «ارتباطات پروژه‌ها» — برای هر پروژه، فهرست کامل هر ۴ نوع ارتباطی که
    توی کارت/ردیف پروژه نشون داده می‌شه: شاخص‌ها (کلان+عملیاتی)، راهبردهای TOWS، ریسک‌ها،
    و ردیابی خودکار منشأ. کد و نام پروژه برای هر گروه ادغام (merge) می‌شن تا خواناتر باشه."""
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:roadmap")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ارتباطات پروژه‌ها"
    ws.sheet_view.rightToLeft = True

    headers = ["کد پروژه", "نام پروژه", "نوع ارتباط", "نام آیتم مرتبط", "جزئیات تکمیلی"]
    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    thin = Side(style="thin", color="D9D3C4")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for col, title in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    TYPE_FILL = {
        "شاخص کلان/عملیاتی": "EAF1F7",
        "راهبرد TOWS": "FDF3E7",
        "ریسک": "FBEAEA",
        "ردیابی خودکار منشأ": "ECE8F5",
    }

    row_i = 2
    qs = Initiative.objects.all().prefetch_related(
        "source_kpi", "source_operational_kpi", "source_tows", "source_risk", "source_tows__source_items",
    )
    for init in qs:
        rel_rows = []
        for k in init.source_kpi.all():
            rel_rows.append(("شاخص کلان/عملیاتی", f"{k.code} — {k.name}", ""))
        for k in init.source_operational_kpi.all():
            rel_rows.append(("شاخص کلان/عملیاتی", f"{k.code} — {k.title}", ""))
        for t in init.source_tows.all():
            rel_rows.append(("راهبرد TOWS", f"{t.get_category_display()} — {t.text}", ""))
        for r in init.source_risk.all():
            rel_rows.append(("ریسک", r.title, ""))
        for o in init.traced_origins:
            rel_rows.append(("ردیابی خودکار منشأ", o["source_detail"], f"از طریق راهبرد: {o['tows'].get_category_display()}"))

        if not rel_rows:
            rel_rows = [("—", "بدون ارتباط ثبت‌شده", "")]

        start_row = row_i
        for rtype, item, detail in rel_rows:
            ws.cell(row=row_i, column=1, value=init.code or "—")
            ws.cell(row=row_i, column=2, value=init.title)
            ws.cell(row=row_i, column=3, value=rtype)
            ws.cell(row=row_i, column=4, value=item)
            ws.cell(row=row_i, column=5, value=detail)
            fill_color = TYPE_FILL.get(rtype)
            for col in range(1, 6):
                cell = ws.cell(row=row_i, column=col)
                cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
                cell.border = border
                if col == 3 and fill_color:
                    cell.fill = PatternFill(start_color=fill_color, end_color=fill_color, fill_type="solid")
            row_i += 1

        end_row = row_i - 1
        if end_row > start_row:
            ws.merge_cells(start_row=start_row, start_column=1, end_row=end_row, end_column=1)
            ws.merge_cells(start_row=start_row, start_column=2, end_row=end_row, end_column=2)
        ws.cell(row=start_row, column=1).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=start_row, column=2).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.cell(row=start_row, column=1).font = Font(bold=True)
        ws.cell(row=start_row, column=2).font = Font(bold=True)

    widths = [14, 34, 20, 46, 30]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT Initiative Relationships Excel", f"{qs.count()} پروژه")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="ertebatat-projeh-ha.xlsx"'
    return response


@login_required
def initiative_import(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:roadmap")

    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:roadmap")

    import openpyxl

    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:roadmap")

    def _s(v):
        return "" if v is None else str(v).strip()

    business_units_by_name = {b.name: b for b in BusinessUnit.objects.all()}
    created, updated, skipped = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not row[1]:
            continue
        code = _s(row[0]) if len(row) > 0 else ""
        title = _s(row[1])
        if not title:
            skipped += 1
            continue
        owner = _s(row[3]) if len(row) > 3 else ""
        work_group = _s(row[4]) if len(row) > 4 else ""
        division = _s(row[5]) if len(row) > 5 else ""
        bu_name = _s(row[6]) if len(row) > 6 else ""
        business_unit = business_units_by_name.get(bu_name)
        try:
            start_date = jalali_str_to_gregorian(_s(row[7])) if len(row) > 7 and _s(row[7]) else None
            end_date = jalali_str_to_gregorian(_s(row[8])) if len(row) > 8 and _s(row[8]) else None
        except Exception:
            start_date, end_date = None, None
        if not start_date or not end_date:
            skipped += 1
            continue
        try:
            progress = int(row[9]) if len(row) > 9 and row[9] not in (None, "") else 0
        except (TypeError, ValueError):
            progress = 0
        status_label = _s(row[10]) if len(row) > 10 else ""
        status = _INITIATIVE_STATUS_LABEL_TO_KEY.get(status_label, "in_progress")
        type_label = _s(row[2]) if len(row) > 2 else ""
        item_type = _INITIATIVE_TYPE_LABEL_TO_KEY.get(type_label, "project")

        if code:
            existing = Initiative.objects.filter(code=code).first()
        else:
            existing = Initiative.objects.filter(title=title, code="").first()
        defaults = dict(
            code=code, item_type=item_type, owner=owner, work_group=work_group, division=division, business_unit=business_unit,
            start_date=start_date, end_date=end_date, progress=progress, status=status,
        )
        if len(row) > 11:  # ستون «مدیر پروژه» (فایل‌های قدیمی بدون این ستون مقدار فعلی را نگه می‌دارند)
            defaults["project_manager"] = _s(row[11])
        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            updated += 1
        else:
            Initiative.objects.create(title=title, **defaults)
            created += 1

    _log_action(request, "IMPORT Initiative Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(request, f"وارد کردن انجام شد: {created} پروژه جدید، {updated} پروژه به‌روزرسانی‌شده، {skipped} ردیف نامعتبر رد شد.")
    return redirect("strategic:roadmap")


@login_required
def initiative_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_initiative"):
        _obj = get_object_or_404(Initiative, pk=pk)
        _label = str(_obj)
        bu_pk = _obj.business_unit_id
        _obj.delete()
        _log_action(request, "DELETE Initiative", _label)
        if bu_pk:
            return redirect(reverse("strategic:roadmap") + f"?bu={bu_pk}")
    return redirect("strategic:roadmap")


# ---------------- Market / competitive intelligence ----------------

def _compute_trends(items, value_attr, group_attr=None):
    """برای هر آیتم توی یه لیست مرتب‌شده (جدید به قدیم — همون ordering پیش‌فرض هر مدل)،
    درصد تغییر نسبت به آخرین رکورد قبلی (قدیمی‌تر) با همون group_attr رو محاسبه و
    به‌عنوان attribute موقت `trend_pct` روی خودِ آبجکت می‌ذاره. اگه group_attr داده نشه،
    کل لیست به‌عنوان یه سری زمانی واحد در نظر گرفته می‌شه (مثلاً برای شاخص‌هایی که
    خودشون تکراری نیستن، فقط دوره‌به‌دوره ثبت می‌شن)."""
    items = list(items)
    groups = {}
    for item in items:
        key = getattr(item, group_attr) if group_attr else "_all_"
        groups.setdefault(key, []).append(item)
    for group_items in groups.values():
        for i, item in enumerate(group_items):
            item.trend_pct = None
            if i + 1 < len(group_items):
                current = getattr(item, value_attr)
                previous = getattr(group_items[i + 1], value_attr)
                if current is not None and previous not in (None, 0):
                    try:
                        item.trend_pct = round((float(current) - float(previous)) / float(previous) * 100, 1)
                    except (TypeError, ValueError, ZeroDivisionError):
                        item.trend_pct = None
    return items


def market_intel_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:market_intel")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from .market_intel_sheets import get_sheet_specs

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    total_rows = 0
    for spec in get_sheet_specs():
        ws = wb.create_sheet(title=spec["sheet_name"][:31])  # اکسل اسم شیت رو حداکثر ۳۱ کاراکتر قبول می‌کنه
        ws.sheet_view.rightToLeft = True
        for col, col_def in enumerate(spec["columns"], start=1):
            cell = ws.cell(row=1, column=col, value=col_def[0])
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        for row_i, obj in enumerate(spec["model"].objects.all(), start=2):
            for col, col_def in enumerate(spec["columns"], start=1):
                label, field, ftype = col_def[0], col_def[1], col_def[2]
                raw = getattr(obj, field)
                if ftype == "jalali_date":
                    val = gregorian_to_jalali_str(raw) if raw else ""
                elif ftype == "choice":
                    choices_map = col_def[3]
                    val = choices_map.get(raw, raw)
                else:
                    val = raw if raw is not None else ""
                ws.cell(row=row_i, column=col, value=val)
            total_rows += 1

        for col in range(1, len(spec["columns"]) + 1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = 26

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT MarketIntel Excel", f"{total_rows} ردیف در {len(get_sheet_specs())} شیت")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="hoosh-bazar.xlsx"'
    return response


def market_intel_import(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:market_intel")
    if request.method != "POST" or "excel_file" not in request.FILES:
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:market_intel")

    import openpyxl
    from .market_intel_sheets import get_sheet_specs

    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
    except Exception as e:
        messages.error(request, f"فایل اکسل قابل‌خواندن نیست: {e}")
        return redirect("strategic:market_intel")

    def _s(v):
        return str(v).strip() if v is not None else ""

    total_created, total_updated, total_skipped = 0, 0, 0
    sheet_errors = []

    for spec in get_sheet_specs():
        sheet_title = spec["sheet_name"][:31]
        if sheet_title not in wb.sheetnames:
            continue
        ws = wb[sheet_title]
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        for row in rows:
            if not any(row):
                continue
            values = {}
            valid_row = True
            for col_idx, col_def in enumerate(spec["columns"]):
                label, field, ftype = col_def[0], col_def[1], col_def[2]
                raw = row[col_idx] if col_idx < len(row) else None
                if ftype == "jalali_date":
                    try:
                        values[field] = jalali_str_to_gregorian(_s(raw)) if _s(raw) else None
                    except Exception:
                        values[field] = None
                elif ftype == "choice":
                    choices_map = col_def[3]
                    reverse_map = {v: k for k, v in choices_map.items()}
                    values[field] = reverse_map.get(_s(raw), list(choices_map.keys())[0] if raw is None else _s(raw))
                elif ftype in ("number", "decimal"):
                    try:
                        values[field] = raw if raw not in (None, "") else None
                    except Exception:
                        values[field] = None
                else:
                    values[field] = _s(raw)

            key_filter = {k: values.get(k) for k in spec["natural_key"]}
            if not all(key_filter.values()):
                total_skipped += 1
                continue
            try:
                existing = spec["model"].objects.filter(**key_filter).first()
                if existing:
                    for k, v in values.items():
                        setattr(existing, k, v)
                    existing.save()
                    total_updated += 1
                else:
                    spec["model"].objects.create(**values)
                    total_created += 1
            except Exception as e:
                sheet_errors.append(f"{spec['sheet_name']}: {e}")
                total_skipped += 1

    _log_action(request, "IMPORT MarketIntel Excel", f"{total_created} جدید، {total_updated} به‌روزشده، {total_skipped} ردشده")
    msg = f"وارد کردن انجام شد: {total_created} رکورد جدید، {total_updated} به‌روزرسانی‌شده."
    if total_skipped:
        msg += f" ({total_skipped} ردیف رد شد)"
    messages.success(request, msg)
    if sheet_errors:
        messages.warning(request, "برخی خطاها: " + " | ".join(sheet_errors[:5]))
    return redirect("strategic:market_intel")


@guest_gate('market_intel')
def market_intel(request):
    # نگاشت هر «نوع فرم» به (مدل، فرم، مجوز پایه‌ی نام مدل جنگو)
    FORM_MAP = {
        "exchange_rate": (ExchangeRate, ExchangeRateForm),
        "legal_trade": (LegalTradeRequirement, LegalTradeRequirementForm),
        "vehicle_market": (VehicleMarketStat, VehicleMarketStatForm),
        "ev_trend": (EVTrend, EVTrendForm),
        "csat_benchmark": (CustomerSatisfactionBenchmark, CustomerSatisfactionBenchmarkForm),
        "supplier": (SupplierCondition, SupplierConditionForm),
        "interest_inflation": (InterestInflationRate, InterestInflationRateForm),
        "labor_market": (LaborMarketStat, LaborMarketStatForm),
        "raw_material": (DomesticRawMaterial, DomesticRawMaterialForm),
        "vehicle_loan": (VehicleLoanRate, VehicleLoanRateForm),
        "parts_trade": (VehiclePartsTradeStat, VehiclePartsTradeStatForm),
        "electronic_part": (StrategicElectronicPart, StrategicElectronicPartForm),
        "report": (MarketIntelReport, MarketIntelReportForm),
        "competitor": (Competitor, CompetitorForm),
    }

    forms_ctx = {}
    active_panel = "exchange_rate"
    if request.method == "POST":
        form_kind = request.POST.get("form_kind")
        active_panel = request.POST.get("active_panel") or form_kind or "exchange_rate"
        if form_kind in FORM_MAP:
            model_cls, form_cls = FORM_MAP[form_kind]
            model_name = model_cls._meta.model_name
            obj_id = request.POST.get("obj_id")
            perm = f"strategic.change_{model_name}" if obj_id else f"strategic.add_{model_name}"
            if _has_perm(request, perm):
                instance = get_object_or_404(model_cls, pk=obj_id) if obj_id else None
                bound_form = form_cls(request.POST, instance=instance, auto_id=f"id_{form_kind}_%s")
                if bound_form.is_valid():
                    bound_form.save()
                    _log_action(request, "UPDATE" if obj_id else "CREATE", f"{form_kind}: {bound_form.instance}")
                    return redirect(f"{reverse('strategic:market_intel')}?tab={active_panel}")
                forms_ctx[form_kind] = bound_form

    for key, (model_cls, form_cls) in FORM_MAP.items():
        if key not in forms_ctx:
            forms_ctx[key] = form_cls(auto_id=f"id_{key}_%s")

    return render(request, "strategic/market_intel.html", {
        "active_page": "market_intel",
        "exchange_rates": _compute_trends(ExchangeRate.objects.all()[:30], "value_rial", "currency_name"),
        "legal_trade_items": LegalTradeRequirement.objects.all()[:50],
        "vehicle_stats": _compute_trends(VehicleMarketStat.objects.all()[:30], "total_production"),
        "ev_trends": EVTrend.objects.all()[:30],
        "csat_benchmarks": CustomerSatisfactionBenchmark.objects.all()[:30],
        "suppliers_domestic": SupplierCondition.objects.filter(supplier_type="domestic"),
        "suppliers_intl": SupplierCondition.objects.filter(supplier_type="international"),
        "interest_inflation": _compute_trends(InterestInflationRate.objects.all()[:30], "inflation_rate"),
        "labor_stats": _compute_trends(LaborMarketStat.objects.all()[:30], "avg_industry_salary", "job_role"),
        "raw_materials": _compute_trends(DomesticRawMaterial.objects.all()[:50], "price", "material_name"),
        "vehicle_loans": _compute_trends(VehicleLoanRate.objects.all()[:30], "interest_rate"),
        "parts_trades": VehiclePartsTradeStat.objects.all()[:30],
        "electronic_parts": _compute_trends(StrategicElectronicPart.objects.all()[:50], "price_usd", "part_name"),
        "competitors": Competitor.objects.all(),
        "reports": MarketIntelReport.objects.all()[:30],
        "forms": forms_ctx,
    })


def market_intel_delete(request, model_key, pk):
    FORM_MAP = {
        "exchange_rate": ExchangeRate, "legal_trade": LegalTradeRequirement,
        "vehicle_market": VehicleMarketStat, "ev_trend": EVTrend,
        "csat_benchmark": CustomerSatisfactionBenchmark, "supplier": SupplierCondition,
        "interest_inflation": InterestInflationRate, "labor_market": LaborMarketStat,
        "raw_material": DomesticRawMaterial, "competitor": Competitor,
        "vehicle_loan": VehicleLoanRate, "parts_trade": VehiclePartsTradeStat,
        "electronic_part": StrategicElectronicPart, "report": MarketIntelReport,
    }
    model_cls = FORM_MAP.get(model_key)
    active_panel = request.POST.get("active_panel") or model_key
    if model_cls and request.method == "POST":
        model_name = model_cls._meta.model_name
        if _has_perm(request, f"strategic.delete_{model_name}"):
            _obj = get_object_or_404(model_cls, pk=pk)
            _label = str(_obj)
            _obj.delete()
            _log_action(request, "DELETE", f"{model_key}: {_label}")
    return redirect(f"{reverse('strategic:market_intel')}?tab={active_panel}")


@guest_gate('market')
def market(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_competitor" if obj_id else "strategic.add_competitor"
        if _has_perm(request, perm):
            instance = get_object_or_404(Competitor, pk=obj_id) if obj_id else None
            form = CompetitorForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE Competitor" if obj_id else "CREATE Competitor", str(form.instance))
                return redirect("strategic:market")
        else:
            form = CompetitorForm()
    else:
        form = CompetitorForm()

    competitors = Competitor.objects.all()
    return render(request, "strategic/market.html", {
        "active_page": "market", "competitors": competitors, "form": form,
    })


@login_required
def competitor_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_competitor"):
        _obj = get_object_or_404(Competitor, pk=pk)
        _label = str(_obj)
        _obj.delete()
        _log_action(request, "DELETE Competitor", _label)
    return redirect("strategic:market_intel")


# ---------------- PESTEL ----------------

@guest_gate('pestel')
def pestel(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_pestelfactor" if obj_id else "strategic.add_pestelfactor"
        if _has_perm(request, perm):
            instance = get_object_or_404(PestelFactor, pk=obj_id) if obj_id else None
            form = PestelFactorForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE PestelFactor" if obj_id else "CREATE PestelFactor", str(form.instance))
                return redirect("strategic:pestel")
        else:
            form = PestelFactorForm()
    else:
        form = PestelFactorForm()

    LETTERS = {"political": "P", "economic": "E", "social": "S",
               "technological": "T", "environmental": "E", "legal": "L"}

    factors = PestelFactor.objects.all().prefetch_related("swot_items__business_unit", "cross_impact_factors", "linked_legal_requirements", "related_stakeholders")
    swot_code_map = _swot_code_map()
    for f in factors:
        for si in f.swot_items.all():
            si.swot_code = swot_code_map.get(si.pk, "")
    grouped = []
    for key, label in PestelFactor.CATEGORY_CHOICES:
        color, soft, icon = PestelFactor.CATEGORY_STYLE[key]
        cat_items = [f for f in factors if f.category == key]
        grouped.append({
            "key": key, "label": label, "color": color, "soft": soft, "icon": icon,
            "letter": LETTERS[key],
            "items": cat_items,
            "summary": cat_items,
        })

    top_factors = sorted(factors, key=lambda f: f.priority_score, reverse=True)[:8]

    return render(request, "strategic/pestel.html", {
        "active_page": "pestel", "grouped": grouped, "form": form, "top_factors": top_factors,
    })


@login_required
def pestel_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_pestelfactor"):
        _obj = get_object_or_404(PestelFactor, pk=pk)
        _label = str(_obj)
        _obj.delete()
        _log_action(request, "DELETE PestelFactor", _label)
    return redirect("strategic:pestel")


# ---------------- تحلیل اثرات متقابل (MICMAC) ----------------

@guest_gate('cross_impact')
def cross_impact(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_crossimpactfactor" if obj_id else "strategic.add_crossimpactfactor"
        if _has_perm(request, perm):
            instance = get_object_or_404(CrossImpactFactor, pk=obj_id) if obj_id else None
            form = CrossImpactFactorForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE CrossImpactFactor" if obj_id else "CREATE CrossImpactFactor", str(form.instance))
                return redirect("strategic:cross_impact")
        else:
            form = CrossImpactFactorForm()
    else:
        form = CrossImpactFactorForm()

    factors = list(CrossImpactFactor.objects.all())
    quadrants = {key: [] for key, _ in CrossImpactFactor.QUADRANT_CHOICES}
    for f in factors:
        quadrants[f.quadrant].append(f)

    return render(request, "strategic/cross_impact.html", {
        "active_page": "cross_impact", "quadrants": quadrants, "form": form,
        "pestel_factors": PestelFactor.objects.all(),
    })


@login_required
def cross_impact_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_crossimpactfactor"):
        obj = get_object_or_404(CrossImpactFactor, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE CrossImpactFactor", label)
    return redirect("strategic:cross_impact")


def _compute_influence_dependence(factors):
    """برای هر عامل، اثرگذاری (مجموع سطر) و وابستگی (مجموع ستون) را از روی ماتریس مستقیم حساب می‌کند."""
    links = {(l.from_factor_id, l.to_factor_id): l.score for l in CrossImpactLink.objects.all()}
    results = []
    for f in factors:
        influence = sum(links.get((f.pk, other.pk), 0) for other in factors if other.pk != f.pk)
        dependence = sum(links.get((other.pk, f.pk), 0) for other in factors if other.pk != f.pk)
        results.append({"factor": f, "influence": influence, "dependence": dependence})
    return results


def _suggest_quadrant(influence, dependence, median_influence, median_dependence):
    if influence >= median_influence and dependence < median_dependence:
        return "driver"
    if influence >= median_influence and dependence >= median_dependence:
        return "relay"
    if influence < median_influence and dependence < median_dependence:
        return "watch"
    return "resultant"


@login_required
@guest_gate('cross_impact_matrix')
def cross_impact_matrix(request):
    factors = list(CrossImpactFactor.objects.all().order_by("order"))

    if request.method == "POST" and _has_perm(request, "strategic.change_crossimpactfactor"):
        action = request.POST.get("action")
        if action == "save_matrix":
            for f in factors:
                for g in factors:
                    if f.pk == g.pk:
                        continue
                    key = f"score_{f.pk}_{g.pk}"
                    val = request.POST.get(key)
                    if val is not None and val != "":
                        CrossImpactLink.objects.update_or_create(
                            from_factor=f, to_factor=g, defaults={"score": int(val)},
                        )
            _log_action(request, "UPDATE CrossImpactLink matrix", "ماتریس اثرات مستقیم به‌روزرسانی شد")
            return redirect("strategic:cross_impact_matrix")

        elif action == "apply_suggestions":
            results = _compute_influence_dependence(factors)
            influences = sorted(r["influence"] for r in results)
            dependences = sorted(r["dependence"] for r in results)
            n = len(results)
            median_influence = influences[n // 2] if n else 0
            median_dependence = dependences[n // 2] if n else 0
            for r in results:
                suggested = _suggest_quadrant(r["influence"], r["dependence"], median_influence, median_dependence)
                r["factor"].quadrant = suggested
                r["factor"].save(update_fields=["quadrant"])
            _log_action(request, "APPLY CrossImpact suggestions", "پیشنهادهای محاسبه‌شده اعمال شد")
            return redirect("strategic:cross_impact")

    results = _compute_influence_dependence(factors)
    influences = sorted(r["influence"] for r in results)
    dependences = sorted(r["dependence"] for r in results)
    n = len(results)
    median_influence = influences[n // 2] if n else 0
    median_dependence = dependences[n // 2] if n else 0
    for r in results:
        r["suggested"] = _suggest_quadrant(r["influence"], r["dependence"], median_influence, median_dependence)
        r["suggested_label"] = dict(CrossImpactFactor.QUADRANT_CHOICES)[r["suggested"]]
        r["current_label"] = dict(CrossImpactFactor.QUADRANT_CHOICES)[r["factor"].quadrant]
        r["changed"] = r["suggested"] != r["factor"].quadrant

    links = {(l.from_factor_id, l.to_factor_id): l.score for l in CrossImpactLink.objects.all()}
    matrix_rows = []
    for f in factors:
        cells = []
        for g in factors:
            if f.pk == g.pk:
                cells.append({"to_factor": g, "is_diag": True, "score": None})
            else:
                cells.append({"to_factor": g, "is_diag": False, "score": links.get((f.pk, g.pk), 0)})
        matrix_rows.append({"from_factor": f, "cells": cells})

    max_influence = max((r["influence"] for r in results), default=1) or 1
    max_dependence = max((r["dependence"] for r in results), default=1) or 1

    plot_left, plot_right = 74, 650
    plot_top, plot_bottom = 26, 396
    for r in results:
        r["plot_x"] = round(plot_left + (r["dependence"] / max_dependence) * (plot_right - plot_left), 1)
        r["plot_y"] = round(plot_bottom - (r["influence"] / max_influence) * (plot_bottom - plot_top), 1)
    plot_median_x = round(plot_left + (median_dependence / max_dependence) * (plot_right - plot_left), 1)
    plot_median_y = round(plot_bottom - (median_influence / max_influence) * (plot_bottom - plot_top), 1)

    return render(request, "strategic/cross_impact_matrix.html", {
        "active_page": "cross_impact", "factors": factors, "results": results, "matrix_rows": matrix_rows,
        "median_influence": median_influence, "median_dependence": median_dependence,
        "max_influence": max_influence, "max_dependence": max_dependence,
        "plot_median_x": plot_median_x, "plot_median_y": plot_median_y,
        "plot_left": plot_left, "plot_right": plot_right, "plot_top": plot_top, "plot_bottom": plot_bottom,
    })


# ---------------- Porter's Five Forces ----------------

@guest_gate('porter')
def porter(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_porterforce" if obj_id else "strategic.add_porterforce"
        if _has_perm(request, perm):
            instance = get_object_or_404(PorterForce, pk=obj_id) if obj_id else None
            form = PorterForceForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE PorterForce" if obj_id else "CREATE PorterForce", str(form.instance))
                return redirect("strategic:porter")
        else:
            form = PorterForceForm()
    else:
        form = PorterForceForm()

    forces = PorterForce.objects.all().prefetch_related("swot_items__business_unit", "cross_impact_factors", "linked_stakeholders")
    swot_code_map = _swot_code_map()
    for f in forces:
        for si in f.swot_items.all():
            si.swot_code = swot_code_map.get(si.pk, "")
    grouped = []
    for key, label in PorterForce.FORCE_CHOICES:
        color, soft, icon = PorterForce.FORCE_STYLE[key]
        cat_items = [f for f in forces if f.force == key]
        grouped.append({
            "key": key, "label": label, "color": color, "soft": soft, "icon": icon,
            "items": cat_items,
        })

    segments, connectors = _wheel_geometry(len(grouped), r_out=194, r_in=82, content_r=142)
    wheel_wedges = [
        dict(group=g, path=seg["path"], content_x=seg["content_x"], content_y=seg["content_y"])
        for g, seg in zip(grouped, segments)
    ]

    return render(request, "strategic/porter.html", {
        "active_page": "porter", "grouped": grouped,
        "wheel_wedges": wheel_wedges, "wheel_connectors": connectors,
        "form": form,
    })


@login_required
def porter_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_porterforce"):
        _obj = get_object_or_404(PorterForce, pk=pk)
        _label = str(_obj)
        _obj.delete()
        _log_action(request, "DELETE PorterForce", _label)
    return redirect("strategic:porter")


# ---------------- McKinsey 7S ----------------

@guest_gate('mckinsey7s')
def mckinsey7s(request):
    for key, _ in McKinsey7S.COMPONENT_CHOICES:
        McKinsey7S.objects.get_or_create(component=key)

    if request.method == "POST":
        comp_id = request.POST.get("obj_id")
        if _has_perm(request, "strategic.change_mckinsey7s"):
            instance = get_object_or_404(McKinsey7S, pk=comp_id)
            form = McKinsey7SForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE McKinsey7S", str(instance))
                return redirect("strategic:mckinsey7s")

    components = list(McKinsey7S.objects.all().prefetch_related("swot_items__business_unit"))
    order = list(dict(McKinsey7S.COMPONENT_CHOICES).keys())
    components.sort(key=lambda c: order.index(c.component))
    for c in components:
        c.color, c.soft, c.icon, c.english, c.group = McKinsey7S.STYLE[c.component]
    center = next((c for c in components if c.group == "center"), None)
    hard_items = [c for c in components if c.group == "hard"]
    soft_items = [c for c in components if c.group == "soft"]

    # کد S1/W1/O1/T1 هیچ‌جا توی دیتابیس ذخیره نمی‌شه — از تابع مشترک می‌گیریمش تا با
    # صفحه‌ی SWOT و بقیه‌ی جاهایی که ازش استفاده می‌کنن یکی باشه.
    swot_code_map = _swot_code_map()
    for c in components:
        for si in c.swot_items.all():
            si.swot_code = swot_code_map.get(si.pk, "")

    return render(request, "strategic/mckinsey7s.html", {
        "active_page": "mckinsey7s", "components": components, "form": McKinsey7SForm(),
        "center": center, "hard_items": hard_items, "soft_items": soft_items,
    })


# ---------------- زنجیره ارزش پورتر (تحلیل محیطی) ----------------

@guest_gate('value_chain')
def value_chain(request):
    for key, _ in ValueChainActivity.ACTIVITY_CHOICES:
        ValueChainActivity.objects.get_or_create(activity=key)

    if request.method == "POST":
        act_id = request.POST.get("obj_id")
        if _has_perm(request, "strategic.change_valuechainactivity"):
            instance = get_object_or_404(ValueChainActivity, pk=act_id)
            form = ValueChainActivityForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE ValueChainActivity", str(instance))
                return redirect("strategic:value_chain")

    activities = list(ValueChainActivity.objects.all().prefetch_related("swot_items__business_unit"))
    swot_code_map = _swot_code_map()
    for a in activities:
        for si in a.swot_items.all():
            si.swot_code = swot_code_map.get(si.pk, "")
    order = list(dict(ValueChainActivity.ACTIVITY_CHOICES).keys())
    activities.sort(key=lambda a: order.index(a.activity))
    primary = [a for a in activities if a.activity_type == "primary"]
    support = [a for a in activities if a.activity_type == "support"]

    return render(request, "strategic/value_chain.html", {
        "active_page": "value_chain", "primary": primary, "support": support, "form": ValueChainActivityForm(),
    })


# ---------------- Strategic map (BSC) ----------------

THEME_PALETTE = ["#0f8a6a", "#1183c9", "#7b5cd6", "#d08a1f", "#17a3a3", "#d6402f", "#8a5a44", "#5a6474"]


def _save_objective_kpi_weights(request, obj):
    """بعد از ذخیره‌ی شاخص‌های وصل‌شده به یک کارت هدف (form.save_m2m)، وزن هر شاخص را
    از فیلدهای kpi_weight_<id> / opkpi_weight_<id> که در فرم پرشده، می‌خواند و ذخیره می‌کند.
    اگر وزنی ارسال نشده یا نامعتبر باشد، مقدار پیش‌فرض ۱۰۰ (وزن مساوی) در نظر گرفته می‌شود."""
    def _clean_weight(raw):
        try:
            w = int(raw)
        except (TypeError, ValueError):
            return 100
        return max(1, min(w, 100))

    for k in obj.linked_kpis.all():
        raw = request.POST.get(f"kpi_weight_{k.pk}")
        ObjectiveKPIWeight.objects.update_or_create(
            objective=obj, kpi=k, defaults={"weight": _clean_weight(raw)},
        )
    for k in obj.linked_operational_kpis.all():
        # فرم کارت دیگر شاخص عملیاتی ندارد؛ وزن‌های قبلی فقط اگر صریحاً ارسال شده باشند تغییر می‌کنند.
        raw = request.POST.get(f"opkpi_weight_{k.pk}")
        if raw is None:
            continue
        ObjectiveOperationalKPIWeight.objects.update_or_create(
            objective=obj, kpi=k, defaults={"weight": _clean_weight(raw)},
        )


@guest_gate('stratmap')
def stratmap(request):
    business_units = _scoped_business_units(request)
    bu_id = request.POST.get("business_unit") or request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]

    themes = list(StrategyTheme.objects.filter(business_unit=current_bu)) if current_bu else []
    theme_color = {}
    for i, t in enumerate(themes):
        t.color = THEME_PALETTE[i % len(THEME_PALETTE)]
        theme_color[t.pk] = t.color

    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_strategicobjective" if obj_id else "strategic.add_strategicobjective"
        instance = get_object_or_404(StrategicObjective, pk=obj_id) if obj_id else None
        if instance and instance.business_unit_id not in [b.pk for b in business_units]:
            messages.error(request, "شما مجاز به ویرایش اهداف این کسب‌وکار نیستید.")
            return redirect("strategic:stratmap")
        if _has_perm(request, perm):
            form = StrategicObjectiveForm(request.POST, instance=instance, business_unit=current_bu)
            if form.is_valid():
                obj = form.save(commit=False)
                if not obj_id and current_bu:
                    obj.business_unit = current_bu
                obj.save()
                form.save_m2m()
                _save_objective_kpi_weights(request, obj)
                _log_action(request, "UPDATE StrategicObjective" if obj_id else "CREATE StrategicObjective", str(obj))
                bu_param = f"?bu={current_bu.pk}" if current_bu else ""
                return redirect(reverse("strategic:stratmap") + bu_param)
        else:
            form = StrategicObjectiveForm(business_unit=current_bu)
    else:
        form = StrategicObjectiveForm(business_unit=current_bu)

    objectives = list(
        StrategicObjective.objects.filter(business_unit=current_bu).select_related("theme", "source_tows").prefetch_related("feeds_into", "linked_kpis", "linked_operational_kpis", "functional_strategies__linked_operational_kpis", "source_tows__source_items")
        if current_bu else StrategicObjective.objects.none()
    )
    for o in objectives:
        o.theme_color = theme_color.get(o.theme_id, "var(--ink-faint)")
        o.theme_name = o.theme.name if o.theme_id else "بدون محور"

    PERSP_KEYS = {"financial": "fin", "customer": "cust", "process": "proc", "learning": "learn"}
    bands = []
    for p_key, p_label in StrategicObjective.PERSPECTIVE_CHOICES:
        bands.append({
            "key": p_key, "css": PERSP_KEYS[p_key], "label": p_label,
            "nodes": [o for o in objectives if o.perspective == p_key],
        })

    links = []
    for o in objectives:
        for target in o.feeds_into.all():
            links.append([f"obj-{o.pk}", f"obj-{target.pk}"])

    org_identity, _ = OrgIdentity.objects.get_or_create(pk=1)

    def _pct_color(pct):
        if pct is None:
            return "#9aa1ab"
        if pct < 80:
            return "#B0413E"
        if pct < 90:
            return "#C97A2B"
        return "#3E7A52"

    def _project_square(kpi_obj):
        """برای یه شاخص (CompanyKPI یا OperationalKPI)، میانگین پیشرفت پروژه‌های
        وصل‌شده به همون شاخص خاص را محاسبه می‌کند و اطلاعات کامل هاور را می‌سازد."""
        inits = list(kpi_obj.initiatives.all())
        if not inits:
            return None
        avg_progress = round(sum(i.progress for i in inits) / len(inits))
        tooltip_items = [
            f"{i.title}{f' ({i.code})' if i.code else ''} — مسئول: {i.owner or '—'} — وضعیت: {i.get_status_display()} — پیشرفت: {i.progress}٪"
            for i in inits
        ]
        return {
            "color": _pct_color(avg_progress),
            "avg": avg_progress,
            "count": len(inits),
            "tip_label": "پروژه‌های وصل به این شاخص",
            "tip_items": tooltip_items,
        }

    kpis_by_objective = {}
    circles_by_objective = {}

    for o in objectives:
        for k in o.linked_kpis.all():
            kpis_by_objective.setdefault(o.pk, []).append({
                "type": "shared", "id": k.pk, "name": f"{k.code} — {k.name}", "unit": k.unit,
                "target": k.target_1405, "actual": k.actual_1405,
                "trend": "flat", "status": "on_track", "owner": "", "period": "",
            })
            circles_by_objective.setdefault(o.pk, []).append({
                "name": f"{k.code} — {k.name}", "target": k.target_1405, "actual": k.actual_1405, "unit": k.unit,
                "pct": k.manual_progress_value, "color": _pct_color(k.manual_progress_value), "project": _project_square(k),
            })
        # شاخص‌های پشتیبان (فقط‌خواندنی): عملیاتیِ استراتژی‌های وظیفه‌ای وصل‌شده به این کارت
        support = _objective_support_kpis(o)
        o.support_count = len(support)
        o.support_tip_items = []
        for k, mgmts in support:
            pct = k.manual_progress_value if k.manual_progress_value is not None else k.progress_pct_1405
            o.support_tip_items.append(
                f"{k.code} — {k.title} — {'، '.join(mgmts)} — تحقق: {str(pct) + '٪' if pct is not None else '—'}"
            )
            kpis_by_objective.setdefault(o.pk, []).append({
                "type": "support", "id": k.pk, "name": f"{k.code} — {k.title}", "unit": k.unit,
                "target": k.target_1405, "actual": k.actual_1405,
                "trend": "flat", "status": "on_track", "owner": "، ".join(mgmts), "period": "",
            })

    for o in objectives:
        o.kpi_count = len(kpis_by_objective.get(o.pk, []))
        o.kpi_circles = circles_by_objective.get(o.pk, [])
    _attach_computed_objective_status(objectives)

    # وزن هر شاخص در هر کارت — برای پرشدن خودکار فیلد وزن هنگام ویرایش یک هدف
    weights_by_objective = {}
    for w in ObjectiveKPIWeight.objects.filter(objective__in=objectives):
        weights_by_objective.setdefault(w.objective_id, {})[f"kpi-{w.kpi_id}"] = w.weight
    for w in ObjectiveOperationalKPIWeight.objects.filter(objective__in=objectives):
        weights_by_objective.setdefault(w.objective_id, {})[f"opkpi-{w.kpi_id}"] = w.weight

    return render(request, "strategic/stratmap.html", {
        "active_page": "stratmap", "bands": bands, "form": form,
        "links": links, "business_units": business_units, "current_bu": current_bu,
        "themes": themes, "theme_form": StrategyThemeForm(), "org_vision": org_identity.vision,
        "kpis_by_objective": kpis_by_objective,
        "weights_by_objective": weights_by_objective,
    })


@login_required
def strategic_kpi_save(request):
    if request.method == "POST":
        obj_id = request.POST.get("kpi_id")
        objective_id = request.POST.get("objective_id")
        perm = "strategic.change_strategickpi" if obj_id else "strategic.add_strategickpi"
        if _has_perm(request, perm):
            instance = get_object_or_404(StrategicKPI, pk=obj_id) if obj_id else None
            form = StrategicKPIForm(request.POST, instance=instance)
            if form.is_valid():
                kpi = form.save(commit=False)
                if not obj_id:
                    kpi.objective_id = objective_id
                kpi.save()
                _log_action(request, "UPDATE StrategicKPI" if obj_id else "CREATE StrategicKPI", str(kpi))
    ref = request.POST.get("next") or reverse("strategic:stratmap")
    return redirect(ref)


@login_required
def strategic_kpi_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_strategickpi"):
        obj = get_object_or_404(StrategicKPI, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE StrategicKPI", label)
    ref = request.POST.get("next") or reverse("strategic:stratmap")
    return redirect(ref)


def stratmap_print(request):
    business_units = list(BusinessUnit.objects.all())
    bu_id = request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]

    objectives = list(
        StrategicObjective.objects.filter(business_unit=current_bu).select_related("theme")
        .prefetch_related("feeds_into", "linked_kpis", "linked_operational_kpis", "functional_strategies__linked_operational_kpis")
        if current_bu else StrategicObjective.objects.none()
    )
    links = []
    for o in objectives:
        o.theme_name = o.theme.name if o.theme_id else ""
        targets = list(o.feeds_into.all())
        o.feeds_codes = [t.code for t in targets]
        for t in targets:
            links.append([f"pcard-{o.pk}", f"pcard-{t.pk}"])
    _attach_computed_objective_status(objectives)

    bands = []
    PERSP_KEYS = {"financial": "fin", "customer": "cust", "process": "proc", "learning": "learn"}
    for p_key, p_label in StrategicObjective.PERSPECTIVE_CHOICES:
        bands.append({"label": p_label, "css": PERSP_KEYS[p_key], "nodes": [o for o in objectives if o.perspective == p_key]})

    return render(request, "strategic/stratmap_print.html", {"current_bu": current_bu, "bands": bands, "links": links})


@login_required
def stratmap_print_full(request):
    """خروجی کامل تک‌صفحه‌ای نقشه استراتژیک — اندازه‌ی صفحه دینامیک، بدون تقسیم به چند برگه."""
    business_units = list(BusinessUnit.objects.all())
    bu_id = request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]

    objectives = list(
        StrategicObjective.objects.filter(business_unit=current_bu).select_related("theme")
        .prefetch_related("feeds_into", "linked_kpis", "linked_operational_kpis", "functional_strategies__linked_operational_kpis")
        if current_bu else StrategicObjective.objects.none()
    )
    links = []
    for o in objectives:
        o.theme_name = o.theme.name if o.theme_id else ""
        targets = list(o.feeds_into.all())
        o.feeds_codes = [t.code for t in targets]
        for t in targets:
            links.append([f"pcard-{o.pk}", f"pcard-{t.pk}"])
    _attach_computed_objective_status(objectives)

    bands = []
    PERSP_KEYS = {"financial": "fin", "customer": "cust", "process": "proc", "learning": "learn"}
    for p_key, p_label in StrategicObjective.PERSPECTIVE_CHOICES:
        bands.append({"label": p_label, "css": PERSP_KEYS[p_key], "nodes": [o for o in objectives if o.perspective == p_key]})

    return render(request, "strategic/stratmap_print_full.html", {"current_bu": current_bu, "bands": bands, "links": links})


@login_required
def theme_add(request):
    if request.method == "POST" and _has_perm(request, "strategic.add_strategytheme"):
        bu_id = request.POST.get("business_unit")
        bu = get_object_or_404(BusinessUnit, pk=bu_id)
        name = request.POST.get("name", "").strip()
        if name:
            StrategyTheme.objects.create(business_unit=bu, name=name, order=bu.themes.count())
            _log_action(request, "CREATE StrategyTheme", f"{bu.name} — {name}")
        return redirect(reverse("strategic:stratmap") + f"?bu={bu.pk}")
    return redirect("strategic:stratmap")


@login_required
def theme_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_strategytheme"):
        _obj = get_object_or_404(StrategyTheme, pk=pk)
        bu_pk = _obj.business_unit_id
        _label = str(_obj)
        _obj.delete()
        _log_action(request, "DELETE StrategyTheme", _label)
        return redirect(reverse("strategic:stratmap") + f"?bu={bu_pk}")
    return redirect("strategic:stratmap")


@login_required
def objective_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_strategicobjective"):
        _obj = get_object_or_404(StrategicObjective, pk=pk)
        _label = str(_obj)
        bu_pk = _obj.business_unit_id
        _obj.delete()
        _log_action(request, "DELETE StrategicObjective", _label)
        if bu_pk:
            return redirect(reverse("strategic:stratmap") + f"?bu={bu_pk}")
    return redirect("strategic:stratmap")


@login_required
def business_unit_add(request):
    if request.method == "POST" and _has_perm(request, "strategic.add_businessunit"):
        name = request.POST.get("name", "").strip()
        archetype = request.POST.get("archetype", "other")
        next_page = request.POST.get("next", "strategic:stratmap")
        if name:
            bu = BusinessUnit.objects.create(name=name, archetype=archetype, order=BusinessUnit.objects.count())
            _log_action(request, "CREATE BusinessUnit", name)
            return redirect(reverse(next_page) + f"?bu={bu.pk}")
        return redirect(next_page)
    return redirect("strategic:stratmap")


# ---------------- بوم کسب‌وکار (Business Model Canvas) ----------------

CANVAS_BLOCKS = [
    # key, عنوان، عنوان لاتین، آیکن، رنگ، سؤال راهنما
    ("partners", "شرکای کلیدی", "Key Partners", "fa-handshake", "#6d5bd0",
     "چه تأمین‌کنندگان و شرکایی برای ارائه ارزش لازم‌اند؟ چه منابع یا فعالیت‌هایی را از آن‌ها می‌گیریم؟"),
    ("activities", "فعالیت‌های کلیدی", "Key Activities", "fa-gears", "#1183c9",
     "برای ارائه پیشنهاد ارزش، کانال‌ها و حفظ ارتباط، مهم‌ترین کارهایی که باید انجام شود کدام‌اند؟"),
    ("resources", "منابع کلیدی", "Key Resources", "fa-warehouse", "#0f8a6a",
     "چه دارایی‌های فیزیکی، انسانی، فکری و مالی برای اجرای مدل کسب‌وکار ضروری است؟"),
    ("value", "پیشنهاد ارزش", "Value Propositions", "fa-gem", "#d64528",
     "چه ارزشی به مشتری می‌دهیم؟ کدام مسئله او را حل می‌کنیم و کدام نیاز را برطرف می‌کنیم؟"),
    ("relations", "ارتباط با مشتری", "Customer Relationships", "fa-heart", "#c2417f",
     "هر بخش از مشتریان چه نوع ارتباطی (جذب، حفظ، توسعه) از ما انتظار دارد؟"),
    ("channels", "کانال‌ها", "Channels", "fa-route", "#d08a1f",
     "مشتری از چه مسیرهایی ما را پیدا می‌کند، خدمت را می‌خرد و تحویل می‌گیرد و پشتیبانی می‌شود؟"),
    ("segments", "بخش‌های مشتریان", "Customer Segments", "fa-users", "#0a7c8c",
     "برای چه کسانی ارزش خلق می‌کنیم؟ مهم‌ترین مشتریان ما چه گروه‌هایی هستند؟"),
    ("costs", "ساختار هزینه", "Cost Structure", "fa-coins", "#5a6474",
     "مهم‌ترین هزینه‌های ذاتی این مدل چیست؟ کدام منابع و فعالیت‌ها بیشترین هزینه را دارند؟"),
    ("revenue", "جریان‌های درآمدی", "Revenue Streams", "fa-sack-dollar", "#2a8f3c",
     "مشتری برای چه ارزشی و به چه شکلی (فروش، کارمزد، اشتراک، خدمت) پول می‌پردازد؟"),
]
_CANVAS_KEYS = [b[0] for b in CANVAS_BLOCKS]


def _canvas_pick_bu(request, business_units):
    bu_id = request.POST.get("business_unit") or request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]
    return current_bu


def _canvas_blocks_for(current_bu):
    """فهرست ۹ بلوک با موارد هر کدام + شمارنده‌ها."""
    items = list(BusinessCanvasItem.objects.filter(business_unit=current_bu)) if current_bu else []
    blocks = []
    for key, title, en, icon, color, hint in CANVAS_BLOCKS:
        its = [i for i in items if i.block == key]
        blocks.append({
            "key": key, "title": title, "en": en, "icon": icon, "color": color, "hint": hint,
            "items": its, "count": len(its),
            "limit": 7 if key in ("partners", "value", "segments") else (4 if key in ("costs", "revenue") else 3),
            "draft": sum(1 for i in its if i.status == "draft"),
        })
    filled = sum(1 for b in blocks if b["count"])
    return blocks, {
        "total": len(items),
        "draft": sum(1 for i in items if i.status == "draft"),
        "filled": filled,
        "pct": round(filled * 100 / 9),
        "empty_titles": [b["title"] for b in blocks if not b["count"]],
    }


@guest_gate('business_canvas')
def business_canvas(request):
    business_units = _scoped_business_units(request)
    current_bu = _canvas_pick_bu(request, business_units)
    bu_param = f"?bu={current_bu.pk}" if current_bu else ""

    if request.method == "POST" and current_bu:
        if not request.user.is_authenticated:
            return redirect("strategic:login")
        action = request.POST.get("action", "save")
        if action == "approve_all":
            if _has_perm(request, "strategic.change_businesscanvasitem"):
                n = BusinessCanvasItem.objects.filter(business_unit=current_bu, status="draft").update(status="approved")
                _log_action(request, "APPROVE BusinessCanvasItem", f"{current_bu} x{n}")
                messages.success(request, f"{n} مورد پیش‌نویس تأیید شد.")
            return redirect(reverse("strategic:business_canvas") + bu_param)
        block = request.POST.get("block", "")
        obj_id = request.POST.get("obj_id")
        text = (request.POST.get("text") or "").strip()[:300]
        note = (request.POST.get("note") or "").strip()
        status = request.POST.get("status", "approved")
        if status not in ("approved", "draft"):
            status = "approved"
        if block in _CANVAS_KEYS and text:
            perm = "strategic.change_businesscanvasitem" if obj_id else "strategic.add_businesscanvasitem"
            instance = get_object_or_404(BusinessCanvasItem, pk=obj_id) if obj_id else None
            if instance and instance.business_unit_id not in [b.pk for b in business_units]:
                messages.error(request, "شما مجاز به ویرایش موارد این کسب‌وکار نیستید.")
                return redirect("strategic:business_canvas")
            if _has_perm(request, perm):
                if instance:
                    instance.text, instance.status = text, status
                    if "note" in request.POST:
                        instance.note = note
                    if instance.block != block:
                        instance.block = block
                        last = BusinessCanvasItem.objects.filter(business_unit=current_bu, block=block).order_by("-order").first()
                        instance.order = (last.order + 1) if last else 0
                    instance.save()
                    obj = instance
                else:
                    last = BusinessCanvasItem.objects.filter(business_unit=current_bu, block=block).order_by("-order").first()
                    obj = BusinessCanvasItem.objects.create(
                        business_unit=current_bu, block=block, text=text, note=note, status=status,
                        order=(last.order + 1) if last else 0,
                    )
                _log_action(request, "UPDATE BusinessCanvasItem" if obj_id else "CREATE BusinessCanvasItem", str(obj))
        elif not text:
            messages.error(request, "متن مورد نمی‌تواند خالی باشد.")
        return redirect(reverse("strategic:business_canvas") + bu_param)

    blocks, stats = _canvas_blocks_for(current_bu)
    return render(request, "strategic/business_canvas.html", {
        "active_page": "business_canvas",
        "business_units": business_units, "current_bu": current_bu,
        "blocks": blocks, "stats": stats,
        "block_choices": [(b["key"], b["title"]) for b in blocks],
        "hints_json": json.dumps({b["key"]: b["hint"] for b in blocks}, ensure_ascii=False),
    })


@guest_gate('business_canvas')
def business_canvas_print(request):
    business_units = _scoped_business_units(request)
    current_bu = _canvas_pick_bu(request, business_units)
    blocks, stats = _canvas_blocks_for(current_bu)
    return render(request, "strategic/business_canvas_print.html", {
        "current_bu": current_bu, "blocks": blocks, "stats": stats,
        "bm": {b["key"]: b for b in blocks},
    })


@login_required
def business_canvas_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_businesscanvasitem"):
        _obj = get_object_or_404(BusinessCanvasItem, pk=pk)
        if _obj.business_unit_id not in [b.pk for b in _scoped_business_units(request)]:
            messages.error(request, "شما مجاز به حذف موارد این کسب‌وکار نیستید.")
            return redirect("strategic:business_canvas")
        _label = str(_obj)
        bu_pk = _obj.business_unit_id
        _obj.delete()
        _log_action(request, "DELETE BusinessCanvasItem", _label)
        return redirect(reverse("strategic:business_canvas") + f"?bu={bu_pk}")
    return redirect("strategic:business_canvas")


# ---------------- SWOT ----------------

@guest_gate('swot')
def swot(request):
    business_units = _scoped_business_units(request)
    bu_id = request.POST.get("business_unit") or request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]
    bu_param = f"?bu={current_bu.pk}" if current_bu else ""

    if request.method == "POST":
        cat = request.POST.get("category", "")
        obj_id = request.POST.get("obj_id")
        if cat in ("s", "w", "o", "t"):
            perm = "strategic.change_swotitem" if obj_id else "strategic.add_swotitem"
            instance = get_object_or_404(SWOTItem, pk=obj_id) if obj_id else None
            if instance and instance.business_unit_id not in [b.pk for b in business_units]:
                messages.error(request, "شما مجاز به ویرایش موارد این کسب‌وکار نیستید.")
                return redirect("strategic:swot")
            if _has_perm(request, perm):
                form = SWOTItemForm(request.POST, instance=instance)
                if form.is_valid():
                    obj = form.save(commit=False)
                    if not obj_id:
                        obj.business_unit = current_bu
                    obj.save()
                    _log_action(request, "UPDATE SWOTItem" if obj_id else "CREATE SWOTItem", str(obj))
                    return redirect(reverse("strategic:swot") + bu_param)
        elif cat in ("so", "st", "wo", "wt"):
            perm = "strategic.change_towsstrategy" if obj_id else "strategic.add_towsstrategy"
            t_instance = get_object_or_404(TOWSStrategy, pk=obj_id) if obj_id else None
            if t_instance and t_instance.business_unit_id not in [b.pk for b in business_units]:
                messages.error(request, "شما مجاز به ویرایش موارد این کسب‌وکار نیستید.")
                return redirect("strategic:swot")
            if _has_perm(request, perm):
                tform = TOWSStrategyForm(request.POST, instance=t_instance, business_unit=current_bu)
                if tform.is_valid():
                    tobj = tform.save(commit=False)
                    if not obj_id:
                        tobj.business_unit = current_bu
                    tobj.save()
                    tform.save_m2m()
                    _log_action(request, "UPDATE TOWSStrategy" if obj_id else "CREATE TOWSStrategy", str(tobj))
                    return redirect(reverse("strategic:swot") + bu_param)

    if current_bu:
        s_items = list(SWOTItem.objects.filter(category="s", business_unit=current_bu))
        w_items = list(SWOTItem.objects.filter(category="w", business_unit=current_bu))
        o_items = list(SWOTItem.objects.filter(category="o", business_unit=current_bu))
        t_items = list(SWOTItem.objects.filter(category="t", business_unit=current_bu))
    else:
        s_items = w_items = o_items = t_items = []

    def avg_w(items):
        return round(sum(i.weight for i in items) / len(items), 1) if items else 0

    s_score, w_score, o_score, t_score = avg_w(s_items), avg_w(w_items), avg_w(o_items), avg_w(t_items)

    def norm(score):
        return (score - 3) / 2 if score else 0

    internal = norm(s_score) - norm(w_score)
    external = norm(o_score) - norm(t_score)
    pos_x = 50 + internal * 42
    pos_y = 50 - external * 42
    if internal >= 0 and external >= 0:
        posture, posture_color = "راهبرد تهاجمی (SO)", "var(--s)"
        posture_desc = "کسب‌وکار در موقعیت قدرتمندی قرار دارد؛ باید با تکیه بر قوت‌ها، حداکثر بهره را از فرصت‌ها ببرد و بر رشد و توسعه تمرکز کند."
    elif internal >= 0 and external < 0:
        posture, posture_color = "راهبرد تنوع (ST)", "var(--w)"
        posture_desc = "کسب‌وکار با وجود تهدیدهای بیرونی، از قوت داخلی کافی برخوردار است؛ باید این قوت‌ها را برای خنثی‌سازی تهدیدها یا تنوع‌بخشی به‌کار گیرد."
    elif internal < 0 and external >= 0:
        posture, posture_color = "راهبرد بازنگری (WO)", "var(--o)"
        posture_desc = "فرصت‌های بیرونی مناسبی وجود دارد، اما ضعف‌های داخلی مانع بهره‌برداری کامل است؛ اولویت، رفع این ضعف‌هاست."
    else:
        posture, posture_color = "راهبرد تدافعی (WT)", "var(--t)"
        posture_desc = "کسب‌وکار هم‌زمان با ضعف داخلی و تهدید بیرونی روبروست؛ اولویت، کاهش آسیب‌پذیری و پرهیز از تصمیمات پرریسک است."

    tows = {}
    for key, _ in TOWSStrategy.CATEGORY_CHOICES:
        tows[key] = list(
            TOWSStrategy.objects.filter(category=key, business_unit=current_bu)
            .prefetch_related("source_items", "objectives")
        ) if current_bu else []

    swot_items_data = []
    for letter, items in (("S", s_items), ("W", w_items), ("O", o_items), ("T", t_items)):
        for i, it in enumerate(items, start=1):
            it.code = f"{letter}{i}"
            swot_items_data.append({"id": it.pk, "cat": it.category, "code": it.code, "text": it.text})

    return render(request, "strategic/swot.html", {
        "active_page": "swot",
        "business_units": business_units, "current_bu": current_bu,
        "s_items": s_items, "w_items": w_items, "o_items": o_items, "t_items": t_items,
        "s_score": s_score, "w_score": w_score, "o_score": o_score, "t_score": t_score,
        "pos_x": pos_x, "pos_y": pos_y, "posture": posture, "posture_color": posture_color, "posture_desc": posture_desc,
        "internal_dominant": "قوت‌ها بر ضعف‌ها" if internal >= 0 else "ضعف‌ها بر قوت‌ها",
        "external_dominant": "فرصت‌ها بر تهدیدها" if external >= 0 else "تهدیدها بر فرصت‌ها",
        "tows": tows, "swot_items_data": swot_items_data,
        "form": SWOTItemForm(),
        "tows_form": TOWSStrategyForm(business_unit=current_bu),
        "pestel_factors": PestelFactor.objects.all(),
        "porter_forces": PorterForce.objects.all(),
        "stakeholders_list": Stakeholder.objects.all(),
        "scenarios_list": Scenario.objects.all(),
        "s7_components": McKinsey7S.objects.all(),
        "vc_activities": ValueChainActivity.objects.all(),
    })


def swot_print(request):
    business_units = list(BusinessUnit.objects.all())
    bu_id = request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]

    if current_bu:
        s_items = list(SWOTItem.objects.filter(category="s", business_unit=current_bu))
        w_items = list(SWOTItem.objects.filter(category="w", business_unit=current_bu))
        o_items = list(SWOTItem.objects.filter(category="o", business_unit=current_bu))
        t_items = list(SWOTItem.objects.filter(category="t", business_unit=current_bu))
        tows = {key: list(TOWSStrategy.objects.filter(category=key, business_unit=current_bu))
                for key, _ in TOWSStrategy.CATEGORY_CHOICES}
    else:
        s_items = w_items = o_items = t_items = []
        tows = {}

    return render(request, "strategic/swot_print.html", {
        "current_bu": current_bu,
        "s_items": s_items, "w_items": w_items, "o_items": o_items, "t_items": t_items,
        "tows": tows,
    })


@login_required
def swot_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_swotitem"):
        _obj = get_object_or_404(SWOTItem, pk=pk)
        _label = str(_obj)
        bu_pk = _obj.business_unit_id
        _obj.delete()
        _log_action(request, "DELETE SWOTItem", _label)
        if bu_pk:
            return redirect(reverse("strategic:swot") + f"?bu={bu_pk}")
    return redirect("strategic:swot")


@login_required
def tows_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_towsstrategy"):
        _obj = get_object_or_404(TOWSStrategy, pk=pk)
        _label = str(_obj)
        bu_pk = _obj.business_unit_id
        _obj.delete()
        _log_action(request, "DELETE TOWSStrategy", _label)
        if bu_pk:
            return redirect(reverse("strategic:swot") + f"?bu={bu_pk}")
    return redirect("strategic:swot")


# ---------------- Risk register ----------------

@guest_gate('risk')
def risk(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_risk" if obj_id else "strategic.add_risk"
        if _has_perm(request, perm):
            instance = get_object_or_404(Risk, pk=obj_id) if obj_id else None
            form = RiskForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE Risk" if obj_id else "CREATE Risk", str(form.instance))
                return redirect("strategic:risk")
        else:
            form = RiskForm()
    else:
        form = RiskForm()

    risks = list(Risk.objects.all().prefetch_related("related_scenario"))
    risks_sorted = sorted(risks, key=lambda r: -r.residual_score)
    for idx, r in enumerate(risks_sorted, start=1):
        r.display_no = idx  # runtime-only, used for bubble/row numbering

    ZONE_COLOR = {"low": "#2fa96b", "med": "#e3b23c", "high": "#e2792e", "crit": "#d6402f"}

    # ماتریس ۵×۵ (احتمال × شدت اثر) — چون احتمال/اثر می‌توانند اعشاری باشند (طبق فایل رسمی)،
    # هر ریسک برای «جایگذاری روی خانه‌ی ماتریس» به نزدیک‌ترین عدد صحیح ۱ تا ۵ گرد می‌شود؛
    # امتیاز واقعی (RPN) و مقدار دقیق اعشاری در همه‌جای دیگر (جدول، هاور) دست‌نخورده می‌مانند.
    def _bucket(value):
        return min(5, max(1, round(float(value))))

    matrix = []
    for impact in range(5, 0, -1):
        row = []
        for likelihood in range(1, 6):
            s = likelihood * impact
            zone = Risk._zone_of(s)
            cell_risks = [r for r in risks_sorted if _bucket(r.likelihood) == likelihood and _bucket(r.impact) == impact]
            row.append({"zone": zone, "color": ZONE_COLOR[zone], "score": s,
                        "likelihood": likelihood, "impact": impact, "risks": cell_risks})
        matrix.append(row)

    top_risks = risks_sorted[:5]

    categories = []
    for key, label in Risk.CATEGORY_CHOICES:
        n = sum(1 for r in risks if r.category == key)
        categories.append({"key": key, "label": label, "color": Risk.CATEGORY_COLOR[key], "count": n})
    max_cat = max([c["count"] for c in categories], default=0) or 1
    for c in categories:
        c["pct"] = round(c["count"] / max_cat * 100)

    total = len(risks)
    high_or_crit = sum(1 for r in risks if r.residual_score >= 10)
    above_appetite = sum(1 for r in risks if r.residual_score > 9)
    avg_score = round(sum(r.residual_score for r in risks) / total, 1) if total else 0

    return render(request, "strategic/risk.html", {
        "active_page": "risk", "matrix": matrix, "risks": risks_sorted, "top_risks": top_risks,
        "form": form, "categories": categories, "max_cat": max_cat,
        "total": total, "high_or_crit": high_or_crit, "above_appetite": above_appetite,
        "avg_score": avg_score,
    })


@login_required
def risk_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_risk"):
        _obj = get_object_or_404(Risk, pk=pk)
        _label = str(_obj)
        _obj.delete()
        _log_action(request, "DELETE Risk", _label)
    return redirect("strategic:risk")


# ---------------- چشم‌انداز، مأموریت و ارزش‌های سازمانی ----------------
# ویرایش این بخش فقط برای ادمین اصلی (Superuser) مجاز است، نه گروه «ویرایشگران».

def _wheel_geometry(n, cx=200, cy=200, r_out=194, r_in=82, gap_deg=1.6, content_r=142):
    """هندسه‌ی چرخ SVG (پای‌چارت واقعی، نه چیدمان دایره‌ای CSS): برای n قطعه‌ی بیرونی،
    مسیر هر قطعه (donut sector) + مختصات محتوای هر قطعه + نقاط اتصال بین قطعات را
    برمی‌گرداند. زاویه‌ی صفر = بالای چرخ (۱۲)، در جهت عقربه‌های ساعت."""
    if n <= 0:
        return [], []

    def polar(r, deg):
        rad = math.radians(deg)
        return cx + r * math.sin(rad), cy - r * math.cos(rad)

    step = 360.0 / n
    segments = []
    for i in range(n):
        start = i * step + gap_deg / 2
        end = (i + 1) * step - gap_deg / 2
        x1, y1 = polar(r_out, start)
        x2, y2 = polar(r_out, end)
        x3, y3 = polar(r_in, end)
        x4, y4 = polar(r_in, start)
        large_arc = 1 if (end - start) > 180 else 0
        path = (
            f"M {x1:.2f} {y1:.2f} A {r_out} {r_out} 0 {large_arc} 1 {x2:.2f} {y2:.2f} "
            f"L {x3:.2f} {y3:.2f} A {r_in} {r_in} 0 {large_arc} 0 {x4:.2f} {y4:.2f} Z"
        )
        mid = (start + end) / 2
        content_x, content_y = polar(content_r, mid)
        arrow_x, arrow_y = polar(r_in + 14, mid)
        arrow_deg = mid + 180
        segments.append(dict(
            path=path, content_x=round(content_x, 1), content_y=round(content_y, 1),
            arrow_x=round(arrow_x, 1), arrow_y=round(arrow_y, 1), arrow_deg=round(arrow_deg, 1),
        ))

    connectors = []
    for i in range(n):
        x, y = polar(r_out, i * step)
        connectors.append(dict(x=round(x, 1), y=round(y, 1)))

    return segments, connectors


# استانداردهای مدیریتی — نمایشی/ثابت، مطابق پوستر رسمی خط‌مشی سیستم‌های مدیریتی سایپا یدک.
ORG_ISO_STANDARDS = [
    dict(code="ISO 9001:2015", title="مدیریت کیفیت", domain="کلیه فرایندها"),
    dict(code="ISO 10002:2018", title="مدیریت شکایات مشتریان", domain="خدمات پس از فروش"),
    dict(code="ISO 10004:2018", title="اندازه‌گیری رضایت مشتری", domain="بازاریابی و فروش"),
    dict(code="ISO 10015:2019", title="مدیریت آموزش", domain="توسعه منابع انسانی"),
    dict(code="ISO 14001:2015", title="مدیریت زیست‌محیطی", domain="تمامی فعالیت‌ها"),
]

# زنجیره‌ی ارزش ← هدف استراتژیک ← شاخص کلیدی ← پروژه‌های مرتبط — صرفاً نمونه‌ی نمایشی برای
# توضیح نوع ارتباط؛ به داده‌ی واقعی نقشه استراتژیک/KPI وصل نیست (طبق تصمیم صریح کاربر).
ORG_VALUE_CHAIN_SAMPLES = [
    dict(value="مشتری‌مداری", goal="افزایش رضایت مشتریان از خدمات پس از فروش",
         kpi="شاخص رضایت مشتری (CSI)", project="پلتفرم یکپارچه مدیریت ارتباط با مشتری (CRM)"),
]


@guest_gate('org_identity')
def org_identity(request):
    identity, _ = OrgIdentity.objects.get_or_create(pk=1)

    if request.method == "POST" and request.user.is_superuser:
        form_kind = request.POST.get("form_kind")

        if form_kind == "identity":
            identity.vision = request.POST.get("vision", "").strip()
            identity.mission = request.POST.get("mission", "").strip()
            identity.management_statement = request.POST.get("management_statement", "").strip()
            identity.signed_by = request.POST.get("signed_by", "").strip()
            identity.signed_role = request.POST.get("signed_role", "").strip()
            identity.signed_date = request.POST.get("signed_date", "").strip()
            identity.save()
            _log_action(request, "UPDATE OrgIdentity", "چشم‌انداز/مأموریت")
            return redirect("strategic:org_identity")

        elif form_kind == "value":
            obj_id = request.POST.get("obj_id")
            text = request.POST.get("text", "").strip()
            is_center = bool(request.POST.get("is_center"))
            icon = request.POST.get("icon", "").strip() or "fa-solid fa-star"
            color = request.POST.get("color", "").strip() or "#C97A2B"
            definition = request.POST.get("definition", "").strip()
            expected_behaviors = request.POST.get("expected_behaviors", "").strip()
            examples = request.POST.get("examples", "").strip()
            related_policy_id = request.POST.get("related_policy") or None
            related_objective_ids = request.POST.getlist("related_objectives")
            if text:
                field_values = dict(
                    text=text, is_center=is_center, icon=icon, color=color,
                    definition=definition, expected_behaviors=expected_behaviors, examples=examples,
                    related_policy_id=related_policy_id,
                )
                if obj_id:
                    OrgValue.objects.filter(pk=obj_id).update(**field_values)
                    value_obj = OrgValue.objects.get(pk=obj_id)
                else:
                    value_obj = OrgValue.objects.create(order=OrgValue.objects.count(), **field_values)
                value_obj.related_objectives.set(related_objective_ids)
                _log_action(request, "UPDATE OrgValue" if obj_id else "CREATE OrgValue", text)
            return redirect("strategic:org_identity")

        elif form_kind == "policy":
            obj_id = request.POST.get("obj_id")
            number = request.POST.get("number") or 0
            text = request.POST.get("text", "").strip()
            if text:
                if obj_id:
                    QualityPolicyPoint.objects.filter(pk=obj_id).update(number=number, text=text)
                else:
                    QualityPolicyPoint.objects.create(number=number, text=text, order=QualityPolicyPoint.objects.count())
                _log_action(request, "UPDATE QualityPolicyPoint" if obj_id else "CREATE QualityPolicyPoint", text)
            return redirect("strategic:org_identity")

    values = list(OrgValue.objects.all())
    outer_values = [v for v in values if not v.is_center]
    center_value = next((v for v in values if v.is_center), None)
    policy_points = list(QualityPolicyPoint.objects.all())

    segments, connectors = _wheel_geometry(len(outer_values))
    wheel_wedges = [
        dict(value=v, path=seg["path"], content_x=seg["content_x"], content_y=seg["content_y"])
        for v, seg in zip(outer_values, segments)
    ]

    def _obj_summary(o):
        kpis_qs = list(o.kpis.all())
        kpi_labels = [f"{k.code} — {k.name}" for k in kpis_qs]
        # روی هدف کلان، پروژه مستقیم وصل نیست — از طریق شاخص کلان می‌رسیم
        initiatives = []
        seen_init_pks = set()
        for k in kpis_qs:
            for i in k.initiatives.all():
                if i.pk not in seen_init_pks:
                    seen_init_pks.add(i.pk)
                    initiatives.append(i.title)
        return {
            "id": o.pk, "code": o.code, "title": o.title,
            "business_unit": "",
            "kpis": kpi_labels, "initiatives": initiatives,
        }

    values_for_js = {
        str(v.pk): {
            "text": v.text, "icon": v.icon, "color": v.color, "is_center": v.is_center,
            "policy_number": v.related_policy.number if v.related_policy else None,
            "policy_text": v.related_policy.text if v.related_policy else None,
            "objectives": [_obj_summary(o) for o in v.related_objectives.prefetch_related(
                "kpis", "kpis__initiatives"
            )],
        } for v in values
    }

    objective_choices = [
        {"id": o.pk, "code": o.code, "title": o.title, "bu": ""}
        for o in CompanyObjective.objects.all()
    ]

    return render(request, "strategic/org_identity.html", {
        "active_page": "org_identity", "identity": identity,
        "outer_values": outer_values, "center_value": center_value,
        "policy_points": policy_points,
        "wheel_wedges": wheel_wedges, "wheel_connectors": connectors,
        "values_for_js": values_for_js, "objective_choices": objective_choices,
        "iso_standards": ORG_ISO_STANDARDS,
        "value_chain_samples": ORG_VALUE_CHAIN_SAMPLES,
        "icon_choices": OrgValue.ICON_CHOICES,
        "color_choices": OrgValue.COLOR_CHOICES,
    })


def org_value_delete(request, pk):
    if request.method == "POST" and request.user.is_superuser:
        obj = get_object_or_404(OrgValue, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE OrgValue", label)
    return redirect("strategic:org_identity")


def policy_point_delete(request, pk):
    if request.method == "POST" and request.user.is_superuser:
        obj = get_object_or_404(QualityPolicyPoint, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE QualityPolicyPoint", label)
    return redirect("strategic:org_identity")


# ---------------- سناریوهای راهبردی ----------------

@guest_gate('scenarios')
def scenarios(request):
    for key, _ in Scenario.QUADRANT_CHOICES:
        Scenario.objects.get_or_create(quadrant=key)
    axes, _ = ScenarioAxes.objects.get_or_create(pk=1)

    if request.method == "POST":
        form_kind = request.POST.get("form_kind")
        if form_kind == "scenario":
            obj_id = request.POST.get("obj_id")
            if _has_perm(request, "strategic.change_scenario"):
                instance = get_object_or_404(Scenario, pk=obj_id)
                form = ScenarioForm(request.POST, instance=instance)
                if form.is_valid():
                    if form.cleaned_data.get("is_selected"):
                        Scenario.objects.exclude(pk=instance.pk).update(is_selected=False)
                    form.save()
                    # برچسب‌های دستی متن (تکه‌متن ← عامل ماتریس) — از سمت فرانت به‌شکل JSON میان
                    try:
                        raw = json.loads(request.POST.get("highlights_json", "[]"))
                    except (ValueError, TypeError):
                        raw = []
                    instance.highlights.all().delete()
                    valid_factor_ids = set(CrossImpactFactor.objects.values_list("pk", flat=True))
                    new_highlights = []
                    for i, item in enumerate(raw):
                        phrase = str(item.get("phrase", "")).strip()
                        factor_id = item.get("factor_id")
                        if not phrase or factor_id not in valid_factor_ids:
                            continue
                        new_highlights.append(ScenarioHighlight(
                            scenario=instance, cross_impact_factor_id=factor_id, phrase=phrase, order=i,
                        ))
                    if new_highlights:
                        ScenarioHighlight.objects.bulk_create(new_highlights)
                    _log_action(request, "UPDATE Scenario", str(instance))
                    return redirect("strategic:scenarios")
        elif form_kind == "axes":
            if _has_perm(request, "strategic.change_scenarioaxes"):
                form = ScenarioAxesForm(request.POST, instance=axes)
                if form.is_valid():
                    form.save()
                    _log_action(request, "UPDATE ScenarioAxes", "محورهای سناریو")
                    return redirect("strategic:scenarios")
        elif form_kind == "response_strategy":
            scenario_id = request.POST.get("scenario_id")
            obj_id = request.POST.get("obj_id")
            perm = "strategic.change_scenarioresponsestrategy" if obj_id else "strategic.add_scenarioresponsestrategy"
            if _has_perm(request, perm):
                scenario_obj = get_object_or_404(Scenario, pk=scenario_id)
                instance = get_object_or_404(ScenarioResponseStrategy, pk=obj_id) if obj_id else None
                form = ScenarioResponseStrategyForm(request.POST, instance=instance)
                if form.is_valid():
                    strategy = form.save(commit=False)
                    strategy.scenario = scenario_obj
                    if not obj_id:
                        strategy.order = scenario_obj.response_strategies.count() + 1
                    strategy.save()
                    _log_action(request, "UPDATE ScenarioResponseStrategy" if obj_id else "CREATE ScenarioResponseStrategy", str(strategy))
                    return redirect(f"{reverse('strategic:scenarios')}?open_strategies={scenario_obj.quadrant}")
                else:
                    messages.error(request, f"ثبت راهبرد ناموفق بود: {form.errors.as_text()}")

    scenario_map = {s.quadrant: s for s in Scenario.objects.all().prefetch_related("swot_items__business_unit", "risks", "highlights__cross_impact_factor")}
    swot_code_map = _swot_code_map()
    for s in scenario_map.values():
        for si in s.swot_items.all():
            si.swot_code = swot_code_map.get(si.pk, "")
    business_units = list(BusinessUnit.objects.all())
    foggy_tooltip = "\n".join(f"{bu.name} (فرصت و تهدید)" for bu in business_units)

    cross_impact_factors = list(CrossImpactFactor.objects.all().order_by("quadrant", "order"))
    for s in scenario_map.values():
        s.highlights_json = json.dumps([
            {"phrase": h.phrase, "factor_id": h.cross_impact_factor_id} for h in s.highlights.all()
        ], ensure_ascii=False)

    return render(request, "strategic/scenarios.html", {
        "active_page": "scenarios", "scenario_map": scenario_map, "axes": axes,
        "scenario_form": ScenarioForm(), "axes_form": ScenarioAxesForm(instance=axes),
        "foggy_tooltip": foggy_tooltip, "cross_impact_factors": cross_impact_factors,
        "response_strategy_form": ScenarioResponseStrategyForm(),
    })


@login_required
def scenario_response_strategy_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_scenarioresponsestrategy"):
        obj = get_object_or_404(ScenarioResponseStrategy, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE ScenarioResponseStrategy", label)
    return redirect("strategic:scenarios")


# ---------------- اهداف کلان و شاخص‌های سطح کل شرکت ----------------

@guest_gate('company_goals')
def company_goals(request):
    if request.method == "POST":
        form_kind = request.POST.get("form_kind")
        obj_id = request.POST.get("obj_id")

        if form_kind == "objective":
            perm = "strategic.change_companyobjective" if obj_id else "strategic.add_companyobjective"
            if _has_perm(request, perm):
                instance = get_object_or_404(CompanyObjective, pk=obj_id) if obj_id else None
                form = CompanyObjectiveForm(request.POST, instance=instance)
                if form.is_valid():
                    form.save()
                    _log_action(request, "UPDATE CompanyObjective" if obj_id else "CREATE CompanyObjective", str(form.instance))
                    return redirect("strategic:company_goals")

        elif form_kind == "kpi":
            perm = "strategic.change_companykpi" if obj_id else "strategic.add_companykpi"
            if _has_perm(request, perm):
                instance = get_object_or_404(CompanyKPI, pk=obj_id) if obj_id else None
                form = CompanyKPIForm(request.POST, instance=instance)
                if form.is_valid():
                    form.save()
                    _log_action(request, "UPDATE CompanyKPI" if obj_id else "CREATE CompanyKPI", str(form.instance))
                    return redirect("strategic:company_goals")

    kpis = list(CompanyKPI.objects.all().select_related("source_operational_kpi").prefetch_related("objectives").annotate(analysis_count=Count("source_operational_kpi__analysis_reports__rows", distinct=True)))
    objectives = list(CompanyObjective.objects.all().prefetch_related("kpis"))
    grouped = []
    seen_groups = {}
    for o in objectives:
        key = o.group_title
        if key not in seen_groups:
            seen_groups[key] = {"group_title": key, "objectives": []}
            grouped.append(seen_groups[key])
        seen_groups[key]["objectives"].append(o)

    operational_kpi_choices = [
        {
            "id": k.pk, "code": k.code, "title": k.title, "unit": k.unit, "domain": k.domain,
            "target_1404": k.target_1404, "actual_1404": k.actual_1404,
            "target_1405": k.target_1405, "actual_1405": k.actual_1405, "progress_1405": k.progress_1405,
        }
        for k in OperationalKPI.objects.all()
    ]

    return render(request, "strategic/company_goals.html", {
        "active_page": "company_goals", "grouped": grouped, "kpis": kpis,
        "total_objectives": len(objectives),
        "objective_form": CompanyObjectiveForm(),
        "kpi_form": CompanyKPIForm(),
        "operational_kpi_choices": operational_kpi_choices,
    })


@login_required
def company_objective_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_companyobjective"):
        obj = get_object_or_404(CompanyObjective, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE CompanyObjective", label)
    return redirect("strategic:company_goals")


@login_required
@login_required
def company_kpi_refresh_from_source(request):
    if request.method != "POST" or not _has_perm(request, "strategic.change_companykpi"):
        messages.error(request, "این عملیات مجاز نیست.")
        return redirect("strategic:company_goals")

    linked_kpis = CompanyKPI.objects.filter(source_operational_kpi__isnull=False).select_related("source_operational_kpi")
    updated = 0
    for kpi in linked_kpis:
        src = kpi.source_operational_kpi
        # فقط ستون‌های عددی/واحد/حوزه به‌روزرسانی می‌شوند — نام (name) و اهداف مرتبط
        # (objectives) دست‌نخورده باقی می‌مانند، طبق تصمیم کاربر.
        kpi.domain = src.domain
        kpi.unit = src.unit
        kpi.target_1404 = src.target_1404
        kpi.actual_1404 = src.actual_1404
        kpi.target_1405 = src.target_1405
        kpi.actual_1405 = src.actual_1405
        kpi.progress_1405 = src.progress_1405
        kpi.save(update_fields=["domain", "unit", "target_1404", "actual_1404", "target_1405", "actual_1405", "progress_1405"])
        updated += 1

    _log_action(request, "REFRESH CompanyKPI from source", f"{updated} شاخص")
    if updated:
        messages.success(request, f"{updated} شاخص از بانک شاخص‌های عملیاتی به‌روزرسانی شد.")
    else:
        messages.warning(request, "هیچ شاخص کلانی به بانک عملیاتی وصل نیست — چیزی برای به‌روزرسانی نبود.")
    return redirect("strategic:company_goals")


def company_kpi_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_companykpi"):
        obj = get_object_or_404(CompanyKPI, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE CompanyKPI", label)
    return redirect("strategic:company_goals")


# ---------------- اسناد و دستورالعمل‌ها ----------------

@guest_gate('documents')
def documents(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_document" if obj_id else "strategic.add_document"
        if _has_perm(request, perm):
            instance = get_object_or_404(Document, pk=obj_id) if obj_id else None
            form = DocumentForm(request.POST, request.FILES, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE Document" if obj_id else "CREATE Document", str(form.instance))
                return redirect("strategic:documents")
        else:
            form = DocumentForm()
    else:
        form = DocumentForm()

    docs = Document.objects.all()
    upstream = [d for d in docs if d.category == "upstream"]
    guideline = [d for d in docs if d.category == "guideline"]

    return render(request, "strategic/documents.html", {
        "active_page": "documents", "upstream": upstream, "guideline": guideline, "form": form,
    })


def document_download(request, pk):
    doc = get_object_or_404(Document, pk=pk)
    try:
        f = doc.file.open("rb")
    except (FileNotFoundError, ValueError):
        raise Http404("فایل یافت نشد")
    is_pdf = doc.file_ext == "pdf"
    response = FileResponse(f, as_attachment=not is_pdf, filename=doc.file.name.split("/")[-1])
    return response


@login_required
def document_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_document"):
        obj = get_object_or_404(Document, pk=pk)
        label = str(obj)
        obj.file.delete(save=False)
        obj.delete()
        _log_action(request, "DELETE Document", label)
    return redirect("strategic:documents")


# ---------------- ورود/خروجی اکسل شاخص‌های کلیدی شرکت (فقط مدیر سیستم) ----------------

_KPI_EXCEL_HEADERS = [
    "کد", "حوزه (Q/D/C/M)", "شاخص", "واحد سنجش", "هدف سال گذشته", "عملکرد سال گذشته",
    "هدف سال جاری", "عملکرد سال جاری", "درصد تحقق", "صرفاً پایشی (بله/خیر)",
    "اهداف مرتبط (مثلاً O1-O2-O3)", "ملاحظات", "ترتیب نمایش",
]


@login_required
def company_kpi_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:company_goals")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "شاخص‌های کلیدی"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_KPI_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for row_i, k in enumerate(CompanyKPI.objects.all().prefetch_related("objectives"), start=2):
        related = "-".join(o.code for o in k.objectives.all())
        values = [
            k.code, k.domain, k.name, k.unit, k.target_1404, k.actual_1404,
            k.target_1405, k.actual_1405, k.progress_1405, "بله" if k.is_monitoring else "خیر",
            related, k.notes, k.order,
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [8, 14, 34, 12, 10, 12, 10, 12, 12, 14, 22, 24, 10]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT CompanyKPI Excel", f"{CompanyKPI.objects.count()} ردیف")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="shakhes-haye-kelidi.xlsx"'
    return response


@login_required
def company_kpi_import(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:company_goals")

    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:company_goals")

    import openpyxl

    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:company_goals")

    def _s(v):
        return "" if v is None else str(v).strip()

    created, updated, skipped = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not row[0]:
            continue
        code = _s(row[0])
        if not code:
            skipped += 1
            continue
        domain = _s(row[1])[:1].upper() or "Q"
        if domain not in dict(CompanyKPI.DOMAIN_CHOICES):
            domain = "Q"
        name = _s(row[2])
        unit = _s(row[3]) if len(row) > 3 else ""
        target_1404 = clean_number_string(_s(row[4]) if len(row) > 4 else "")
        actual_1404 = clean_number_string(_s(row[5]) if len(row) > 5 else "")
        target_1405 = clean_number_string(_s(row[6]) if len(row) > 6 else "")
        actual_1405 = clean_number_string(_s(row[7]) if len(row) > 7 else "")
        progress_1405 = clean_number_string(_s(row[8]) if len(row) > 8 else "")
        is_monitoring = _s(row[9]).startswith("بل") if len(row) > 9 else False
        related_raw = _s(row[10]) if len(row) > 10 else ""
        notes = _s(row[11]) if len(row) > 11 else ""
        try:
            order = int(row[12]) if len(row) > 12 and row[12] not in (None, "") else 0
        except (TypeError, ValueError):
            order = 0

        kpi, was_created = CompanyKPI.objects.update_or_create(
            code=code,
            defaults=dict(
                domain=domain, name=name, unit=unit,
                target_1404=target_1404, actual_1404=actual_1404,
                target_1405=target_1405, actual_1405=actual_1405,
                progress_1405=progress_1405, is_monitoring=is_monitoring,
                notes=notes, order=order,
            ),
        )
        related_codes = re.findall(r"O\d+", related_raw)
        if related_codes:
            objs = list(CompanyObjective.objects.filter(code__in=related_codes))
            kpi.objectives.set(objs)

        created += 1 if was_created else 0
        updated += 0 if was_created else 1

    _log_action(request, "IMPORT CompanyKPI Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(request, f"وارد کردن انجام شد: {created} شاخص جدید، {updated} شاخص به‌روزرسانی‌شده، {skipped} ردیف نامعتبر رد شد.")
    return redirect("strategic:company_goals")


# ---------------- بانک شاخص‌های عملیاتی (سطح دپارتمانی، جدا از شاخص‌های کلان شرکت) ----------------

_OPKPI_EXCEL_HEADERS = [
    "کد", "عنوان شاخص", "حوزه (Q/D/C/M)", "واحد سنجش", "دپارتمان مالک", "هدف سال گذشته (تجمعی)", "عملکرد سال گذشته (تجمعی)",
    "هدف ماه جاری", "عملکرد ماه جاری", "تحقق ماه جاری",
    "هدف سال جاری (تجمعی)", "عملکرد سال جاری (تجمعی)", "درصد تحقق", "محرمانه (بله/خالی)", "ترتیب نمایش",
]

# شیت دوم فایل اکسل شاخص‌های عملیاتی — داده‌ی روند ماهانه (کاملاً جدا از ماه جاری/تجمعی)،
# فقط برای نمودار روند. هر شاخص می‌تواند چند ردیف داشته باشد (یک ردیف به‌ازای هر سال).
_OPKPI_TREND_SHEET_NAME = "اطلاعات روند شاخص‌ها"
_OPKPI_TREND_MONTHS = [m for _, m in OperationalKPITrendPoint.MONTH_CHOICES]
# توجه: ستون «ردیف» عمداً حذف شده — تطبیق همیشه بر اساس «کد شاخص» انجام می‌شود، نه شماره‌ی ردیف.
_OPKPI_TREND_HEADERS = ["کد شاخص", "عنوان شاخص", "سال"] + [
    f"{kind} {month}" for month in _OPKPI_TREND_MONTHS for kind in ("هدف", "عملکرد")
]
# سالی که همیشه برای همه‌ی شاخص‌ها یک ردیف آماده‌ی پرکردن در شیت روند دارد
# (حتی اگر هنوز هیچ داده‌ای برایش وارد نشده)؛ همان «سال جاری» سامانه (target_1405 و...).
_OPKPI_TREND_CURRENT_YEAR = "1405"


@guest_gate('raw_factors_archive')
def raw_factors_archive(request):
    form = RawIdentifiedFactorForm()
    if request.method == "POST" and request.POST.get("form_kind") == "raw_factor":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_rawidentifiedfactor" if obj_id else "strategic.add_rawidentifiedfactor"
        if _has_perm(request, perm):
            instance = get_object_or_404(RawIdentifiedFactor, pk=obj_id) if obj_id else None
            bound_form = RawIdentifiedFactorForm(request.POST, instance=instance)
            if bound_form.is_valid():
                bound_form.save()
                _log_action(request, "UPDATE RawIdentifiedFactor" if obj_id else "CREATE RawIdentifiedFactor", str(bound_form.instance))
                return redirect("strategic:raw_factors_archive")
            form = bound_form

    items = list(RawIdentifiedFactor.objects.all())
    return render(request, "strategic/raw_factors_archive.html", {
        "active_page": "raw_factors_archive", "items": items, "total": len(items),
        "pestel_count": sum(1 for i in items if i.source_type == "pestel"),
        "porter_count": sum(1 for i in items if i.source_type == "porter"),
        "form": form,
    })


def raw_factor_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_rawidentifiedfactor"):
        obj = get_object_or_404(RawIdentifiedFactor, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE RawIdentifiedFactor", label)
    return redirect("strategic:raw_factors_archive")


_RAW_FACTOR_EXCEL_HEADERS = [
    "شناسه (دست‌نزنید)", "نوع (PESTEL/Porter)", "معاونت/واحد پیشنهاددهنده", "دسته‌بندی", "شرح عامل", "ردیف اصلی در فایل مرجع",
]


def raw_factors_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:raw_factors_archive")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "آرشیو عوامل اولیه"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_RAW_FACTOR_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    source_fa = dict(RawIdentifiedFactor.SOURCE_CHOICES)
    for row_i, r in enumerate(RawIdentifiedFactor.objects.all(), start=2):
        values = [r.pk, source_fa.get(r.source_type, r.source_type), r.department, r.category, r.text, r.row_number]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [12, 16, 26, 24, 60, 16]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT RawIdentifiedFactor Excel", f"{RawIdentifiedFactor.objects.count()} ردیف")
    response = HttpResponse(
        buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="arshiv-avamel-avalie.xlsx"'
    return response


def raw_factors_import(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:raw_factors_archive")
    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:raw_factors_archive")

    import openpyxl
    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:raw_factors_archive")

    source_by_fa = {v: k for k, v in RawIdentifiedFactor.SOURCE_CHOICES}

    def _s(v):
        return "" if v is None else str(v).strip()

    def _i(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    created, updated, skipped = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not (row[4] if len(row) > 4 else None):
            skipped += 1
            continue
        record_id = _i(row[0]) if len(row) > 0 else None
        defaults = dict(
            source_type=source_by_fa.get(_s(row[1]), "pestel") if len(row) > 1 else "pestel",
            department=_s(row[2]) if len(row) > 2 else "",
            category=_s(row[3]) if len(row) > 3 else "",
            text=_s(row[4]),
            row_number=_i(row[5]) or 0 if len(row) > 5 else 0,
        )
        # شناسه‌ی صریح (ستون اول) — همون الگوی مطمئنی که برای ذینفعان/الزامات/عوامل
        # محیطی استفاده کردیم: پر بود = به‌روزرسانی دقیق، خالی بود = رکورد جدید
        existing = RawIdentifiedFactor.objects.filter(pk=record_id).first() if record_id else None
        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            updated += 1
        else:
            RawIdentifiedFactor.objects.create(**defaults)
            created += 1

    _log_action(request, "IMPORT RawIdentifiedFactor Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(request, f"وارد کردن انجام شد: {created} عامل جدید، {updated} به‌روزرسانی‌شده. {skipped} ردیف نامعتبر رد شد.")
    return redirect("strategic:raw_factors_archive")


@guest_gate('operational_kpis')
def operational_kpis(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_operationalkpi" if obj_id else "strategic.add_operationalkpi"
        if _has_perm(request, perm):
            instance = get_object_or_404(OperationalKPI, pk=obj_id) if obj_id else None
            form = OperationalKPIForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE OperationalKPI" if obj_id else "CREATE OperationalKPI", str(form.instance))
                return redirect("strategic:operational_kpis")
    else:
        form = OperationalKPIForm()

    items = list(OperationalKPI.objects.all().annotate(analysis_count=Count("analysis_reports__rows", distinct=True)).prefetch_related("strategic_objectives__business_unit", "promoted_to_company_kpis", "initiatives", "promoted_to_company_kpis__initiatives"))
    for k in items:
        k.all_projects = _kpi_all_initiatives(k)

    # ماسک‌کردن هدف/عملکرد تجمعی سالانه برای کاربر مهمان (بدون لاگین) در شاخص‌های محرمانه.
    # این مقدار واقعی هیچ‌وقت به HTML کاربر مهمان ارسال نمی‌شود؛ به‌جایش یک عدد
    # ساختگی (ولی ثابت برای همان شاخص) تولید می‌شود تا با افکت تار نمایش داده شود.
    import random
    is_guest = not request.user.is_authenticated
    for k in items:
        if k.is_confidential and is_guest:
            rnd = random.Random(k.code)
            k.display_target_1405 = f"{rnd.randint(100, 999)},{rnd.randint(100, 999)}"
            k.display_actual_1405 = f"{rnd.randint(100, 999)},{rnd.randint(100, 999)}"
            k.is_masked = True
        else:
            k.display_target_1405 = k.target_1405
            k.display_actual_1405 = k.actual_1405
            k.is_masked = False

    return render(request, "strategic/operational_kpis.html", {
        "active_page": "operational_kpis", "items": items, "total": len(items),
        "form": OperationalKPIForm() if request.method == "POST" else form,
    })


@login_required
def operational_kpi_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_operationalkpi"):
        obj = get_object_or_404(OperationalKPI, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE OperationalKPI", label)
    return redirect("strategic:operational_kpis")


@login_required
def operational_kpi_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:operational_kpis")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "شاخص‌های عملیاتی"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_OPKPI_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for row_i, k in enumerate(OperationalKPI.objects.all(), start=2):
        values = [
            k.code, k.title, k.domain, k.unit, k.department,
            k.target_1404, k.actual_1404, k.target_month, k.actual_month, k.progress_month,
            k.target_1405, k.actual_1405, k.progress_1405, ("بله" if k.is_confidential else ""), k.order,
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [12, 42, 10, 12, 28, 12, 12, 12, 12, 12, 12, 12, 12, 12, 10]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    # ---- شیت دوم: اطلاعات روند شاخص‌ها (کاملاً جدا از شیت اول) ----
    ws2 = wb.create_sheet(_OPKPI_TREND_SHEET_NAME)
    ws2.sheet_view.rightToLeft = True
    for col, title in enumerate(_OPKPI_TREND_HEADERS, start=1):
        cell = ws2.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    trend_row_i = 2
    trend_point_count = 0
    for k in OperationalKPI.objects.all():
        years_for_kpi = list(
            OperationalKPITrendPoint.objects.filter(kpi=k).order_by("-year").values_list("year", flat=True).distinct()
        )
        # هر شاخص همیشه حداقل یک ردیف آماده برای «سال جاری» دارد — حتی اگر هنوز
        # هیچ داده‌ی روندی برایش وارد نشده باشد — تا کد/عنوان همیشه خودکار پر
        # باشند و کاربر فقط کافی باشد مقادیر ماه‌ها را تایپ کند.
        if _OPKPI_TREND_CURRENT_YEAR not in years_for_kpi:
            years_for_kpi = [_OPKPI_TREND_CURRENT_YEAR] + years_for_kpi
        for year in years_for_kpi:
            points_by_month = {p.month: p for p in OperationalKPITrendPoint.objects.filter(kpi=k, year=year)}
            row_values = [k.code, k.title, year]
            for month in range(1, 13):
                p = points_by_month.get(month)
                row_values.append(p.target if p else "")
                row_values.append(p.actual if p else "")
                if p:
                    trend_point_count += 1
            for col, val in enumerate(row_values, start=1):
                ws2.cell(row=trend_row_i, column=col, value=val)
            trend_row_i += 1

    widths2 = [12, 30, 8] + [11] * (len(_OPKPI_TREND_HEADERS) - 3)
    for col, w in enumerate(widths2, start=1):
        ws2.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT OperationalKPI Excel", f"{OperationalKPI.objects.count()} ردیف، {trend_point_count} نقطه‌ی روند")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="shakhes-haye-amaliati.xlsx"'
    return response


def _s_opkpi(v):
    return "" if v is None else str(v).strip()


def _opkpi_pick_main_sheet(wb):
    """شیت اصلی («شاخص‌های عملیاتی») را همیشه صریحاً با اسمش انتخاب می‌کند —
    نه با wb.active، چون wb.active به شیتی وابسته است که هنگام «ذخیره‌ی آخر در
    اکسل» باز/انتخاب‌شده بوده (نه لزوماً شیت اول) و می‌تواند باعث بشه داده‌ی
    شیت روند به‌اشتباه به‌جای شیت اصلی خوانده بشه."""
    return wb["شاخص‌های عملیاتی"] if "شاخص‌های عملیاتی" in wb.sheetnames else wb.worksheets[0]


# نگاشت فیلد → برچسب فارسی، برای نمایش «قبل → بعد» در پیش‌نمایش ورود از اکسل
_OPKPI_FIELD_LABELS = [
    ("title", "عنوان شاخص"), ("domain", "حوزه"), ("unit", "واحد سنجش"), ("department", "دپارتمان مالک"),
    ("target_1404", "هدف سال گذشته (تجمعی)"), ("actual_1404", "عملکرد سال گذشته (تجمعی)"),
    ("target_month", "هدف ماه جاری"), ("actual_month", "عملکرد ماه جاری"), ("progress_month", "تحقق ماه جاری"),
    ("target_1405", "هدف سال جاری (تجمعی)"), ("actual_1405", "عملکرد سال جاری (تجمعی)"), ("progress_1405", "درصد تحقق"),
    ("is_confidential", "محرمانه"), ("order", "ترتیب نمایش"),
]


def _parse_opkpi_sheet1(ws):
    """شیت اول («شاخص‌های عملیاتی») را می‌خواند و فهرستی از دیکشنری‌های
    پاک‌شده/آماده برمی‌گرداند — بدون هیچ نوشتنی در دیتابیس (فقط خواندن)."""
    rows, skipped = [], 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not row[0]:
            continue
        code = _s_opkpi(row[0])
        if not code:
            skipped += 1
            continue
        domain = _s_opkpi(row[2]).upper() if len(row) > 2 else ""
        if domain not in ("Q", "D", "C", "M"):
            domain = "Q"
        try:
            order = int(row[14]) if len(row) > 14 and row[14] not in (None, "") else 0
        except (TypeError, ValueError):
            order = 0
        rows.append(dict(
            code=code,
            title=_s_opkpi(row[1]) if len(row) > 1 else "",
            domain=domain,
            unit=_s_opkpi(row[3]) if len(row) > 3 else "",
            department=_s_opkpi(row[4]) if len(row) > 4 else "",
            target_1404=clean_number_string(_s_opkpi(row[5]) if len(row) > 5 else ""),
            actual_1404=clean_number_string(_s_opkpi(row[6]) if len(row) > 6 else ""),
            target_month=clean_number_string(_s_opkpi(row[7]) if len(row) > 7 else ""),
            actual_month=clean_number_string(_s_opkpi(row[8]) if len(row) > 8 else ""),
            progress_month=clean_number_string(_s_opkpi(row[9]) if len(row) > 9 else ""),
            target_1405=clean_number_string(_s_opkpi(row[10]) if len(row) > 10 else ""),
            actual_1405=clean_number_string(_s_opkpi(row[11]) if len(row) > 11 else ""),
            progress_1405=clean_number_string(_s_opkpi(row[12]) if len(row) > 12 else ""),
            is_confidential=(_s_opkpi(row[13]) in ("بله", "Yes", "yes", "true", "True", "1")) if len(row) > 13 else False,
            order=order,
        ))
    return rows, skipped


def _parse_opkpi_trend_sheet(ws_trend):
    """شیت دوم («اطلاعات روند شاخص‌ها») را می‌خواند — ستون‌ها: کد شاخص، عنوان
    شاخص (فقط خوانایی)، سال، و بعد هدف/عملکرد هر یک از ۱۲ ماه. فقط خواندن،
    بدون نوشتن در دیتابیس.

    **سازگاری با فایل‌های قدیمی‌تر**: نسخه‌ی اول این شیت (بند ۳۰۲/۳۰۳) یک
    ستون «ردیف» هم در ابتدا داشت که بعداً چون لازم نبود حذف شد (بند ۳۰۴).
    اگر کاربر یکی از آن فایل‌های قدیمی را دوباره وارد کند، از روی سلول اول
    هدر (اگر «ردیف» باشد) تشخیص داده و ستون‌ها یک واحد جابه‌جا خوانده
    می‌شوند — تا شبیه باگ بند ۳۰۳ (جابه‌جایی ستونی) دوباره تکرار نشود."""
    header_first_cell = _s_opkpi(ws_trend.cell(row=1, column=1).value)
    is_legacy_with_row_number = header_first_cell == "ردیف"
    code_col = 1 if is_legacy_with_row_number else 0
    year_col = 3 if is_legacy_with_row_number else 2
    months_start_col = 4 if is_legacy_with_row_number else 3

    points, skipped = [], 0
    for row in ws_trend.iter_rows(min_row=2, values_only=True):
        if not row or not (row[code_col] if len(row) > code_col else None):
            continue
        code = _s_opkpi(row[code_col])
        year = _s_opkpi(row[year_col]) if len(row) > year_col else ""
        if not code or not year:
            skipped += 1
            continue
        for month in range(1, 13):
            col_target = months_start_col + (month - 1) * 2
            col_actual = col_target + 1
            target_val = clean_number_string(_s_opkpi(row[col_target]) if len(row) > col_target else "")
            actual_val = clean_number_string(_s_opkpi(row[col_actual]) if len(row) > col_actual else "")
            points.append(dict(code=code, year=year, month=month, target=target_val, actual=actual_val))
    return points, skipped


def _diff_opkpi_rows(parsed_rows):
    """فقط مقایسه (بدون نوشتن) — برمی‌گرداند: (جدیدها، به‌روزشونده‌ها با فهرست
    تغییرات، تعداد بدون‌تغییر)."""
    existing_by_code = {k.code: k for k in OperationalKPI.objects.all()}
    new_items, updated_items = [], []
    unchanged_count = 0
    for r in parsed_rows:
        existing = existing_by_code.get(r["code"])
        if not existing:
            new_items.append(r)
            continue
        changes = []
        for field, label in _OPKPI_FIELD_LABELS:
            old_val = getattr(existing, field)
            new_val = r[field]
            if old_val != new_val:
                if field == "is_confidential":
                    changes.append((label, "بله" if old_val else "خیر", "بله" if new_val else "خیر"))
                else:
                    changes.append((label, old_val, new_val))
        if changes:
            updated_items.append(dict(code=r["code"], title=r["title"], changes=changes))
        else:
            unchanged_count += 1
    return new_items, updated_items, unchanged_count


def _diff_opkpi_trend(parsed_points, kpi_lookup):
    """فقط مقایسه (بدون نوشتن). kpi_lookup: دیکشنری کد→آبجکتی با .title (می‌تواند
    شاخص واقعی دیتابیس باشد یا یک شاخص تازه که در همین فایل — شیت اول — دارد
    ساخته می‌شود)."""
    month_labels = dict(OperationalKPITrendPoint.MONTH_CHOICES)
    existing_by_key = {
        (p.kpi.code, p.year, p.month): p
        for p in OperationalKPITrendPoint.objects.select_related("kpi").all()
    }
    new_items, updated_items = [], []
    unchanged_count, skipped_unknown = 0, 0
    for pt in parsed_points:
        kpi_obj = kpi_lookup.get(pt["code"])
        if not kpi_obj:
            skipped_unknown += 1
            continue
        existing = existing_by_key.get((pt["code"], pt["year"], pt["month"]))
        if not existing:
            if not pt["target"] and not pt["actual"]:
                continue
            new_items.append(dict(
                code=pt["code"], title=kpi_obj.title, year=pt["year"], month_label=month_labels[pt["month"]],
                target=pt["target"], actual=pt["actual"],
            ))
            continue
        if existing.target != pt["target"] or existing.actual != pt["actual"]:
            updated_items.append(dict(
                code=pt["code"], title=kpi_obj.title, year=pt["year"], month_label=month_labels[pt["month"]],
                old_target=existing.target, old_actual=existing.actual,
                new_target=pt["target"], new_actual=pt["actual"],
            ))
        else:
            unchanged_count += 1
    return new_items, updated_items, unchanged_count, skipped_unknown


def _opkpi_import_tmp_path(token):
    tmp_dir = os.path.join(settings.BASE_DIR, "tmp_imports")
    os.makedirs(tmp_dir, exist_ok=True)
    return os.path.join(tmp_dir, f"opkpi_{token}.xlsx")


@login_required
def operational_kpi_import(request):
    """قدم اول: فایل اکسل را می‌خواند، با اطلاعات فعلی سامانه مقایسه می‌کند و یک
    صفحه‌ی پیش‌نمایش («قبل → بعد») نشان می‌دهد — هنوز هیچ‌چیزی در دیتابیس
    نوشته نمی‌شود. تأیید نهایی با operational_kpi_import_apply انجام می‌شود."""
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:operational_kpis")

    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:operational_kpis")

    import openpyxl

    uploaded = request.FILES["excel_file"]
    file_bytes = uploaded.read()

    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        ws = _opkpi_pick_main_sheet(wb)
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:operational_kpis")

    parsed_rows, skipped = _parse_opkpi_sheet1(ws)
    new_items, updated_items, unchanged_count = _diff_opkpi_rows(parsed_rows)

    has_trend_sheet = _OPKPI_TREND_SHEET_NAME in wb.sheetnames
    trend_new, trend_updated, trend_unchanged_count, trend_skipped = [], [], 0, 0
    if has_trend_sheet:
        parsed_points, trend_skipped = _parse_opkpi_trend_sheet(wb[_OPKPI_TREND_SHEET_NAME])

        class _PendingKPI:
            def __init__(self, code, title):
                self.code, self.title = code, title

        kpi_lookup = {k.code: k for k in OperationalKPI.objects.all()}
        for r in parsed_rows:
            kpi_lookup.setdefault(r["code"], _PendingKPI(r["code"], r["title"]))

        trend_new, trend_updated, trend_unchanged_count, trend_skip_unknown = _diff_opkpi_trend(parsed_points, kpi_lookup)
        trend_skipped += trend_skip_unknown

    if not new_items and not updated_items and not trend_new and not trend_updated:
        messages.info(request, "هیچ تغییری در این فایل نسبت به اطلاعات فعلی سامانه پیدا نشد؛ چیزی برای اعمال وجود ندارد.")
        return redirect("strategic:operational_kpis")

    # فایل موقت قبلیِ همین کاربر (اگر تأیید/انصراف نشده بود) پاک شود تا انباشته نشه
    old_token = request.session.get("opk_import_pending_token")
    if old_token:
        old_path = _opkpi_import_tmp_path(old_token)
        if os.path.exists(old_path):
            os.remove(old_path)

    token = uuid.uuid4().hex
    with open(_opkpi_import_tmp_path(token), "wb") as f:
        f.write(file_bytes)
    request.session["opk_import_pending_token"] = token

    return render(request, "strategic/operational_kpi_import_preview.html", {
        "active_page": "operational_kpis",
        "token": token,
        "original_filename": uploaded.name,
        "new_items": new_items, "updated_items": updated_items,
        "unchanged_count": unchanged_count, "skipped": skipped,
        "has_trend_sheet": has_trend_sheet,
        "trend_new": trend_new, "trend_updated": trend_updated,
        "trend_unchanged_count": trend_unchanged_count, "trend_skipped": trend_skipped,
    })


@login_required
def operational_kpi_import_apply(request):
    """قدم دوم (تأیید نهایی): فایل موقتی که در قدم پیش‌نمایش ذخیره شده بود را
    واقعاً در دیتابیس می‌نویسد."""
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:operational_kpis")
    if request.method != "POST":
        return redirect("strategic:operational_kpis")

    token = request.POST.get("token", "")
    if not token or token != request.session.get("opk_import_pending_token"):
        messages.error(request, "این پیش‌نمایش دیگر معتبر نیست (شاید منقضی شده). لطفاً دوباره فایل اکسل را انتخاب کنید.")
        return redirect("strategic:operational_kpis")

    tmp_path = _opkpi_import_tmp_path(token)
    if not os.path.exists(tmp_path):
        messages.error(request, "فایل موقت پیدا نشد؛ لطفاً دوباره فایل اکسل را وارد کنید.")
        return redirect("strategic:operational_kpis")

    import openpyxl

    with open(tmp_path, "rb") as f:
        wb = openpyxl.load_workbook(f, data_only=True)
    ws = _opkpi_pick_main_sheet(wb)

    parsed_rows, skipped = _parse_opkpi_sheet1(ws)
    created, updated = 0, 0
    for r in parsed_rows:
        _, was_created = OperationalKPI.objects.update_or_create(
            code=r["code"], defaults={k: v for k, v in r.items() if k != "code"},
        )
        created += 1 if was_created else 0
        updated += 0 if was_created else 1

    trend_points_written, trend_rows_skipped = 0, 0
    if _OPKPI_TREND_SHEET_NAME in wb.sheetnames:
        parsed_points, trend_rows_skipped = _parse_opkpi_trend_sheet(wb[_OPKPI_TREND_SHEET_NAME])
        kpi_by_code = {k.code: k for k in OperationalKPI.objects.all()}
        for pt in parsed_points:
            kpi_obj = kpi_by_code.get(pt["code"])
            if not kpi_obj:
                trend_rows_skipped += 1
                continue
            if not pt["target"] and not pt["actual"]:
                if not OperationalKPITrendPoint.objects.filter(kpi=kpi_obj, year=pt["year"], month=pt["month"]).exists():
                    continue
            OperationalKPITrendPoint.objects.update_or_create(
                kpi=kpi_obj, year=pt["year"], month=pt["month"],
                defaults=dict(target=pt["target"], actual=pt["actual"]),
            )
            trend_points_written += 1

    try:
        os.remove(tmp_path)
    except OSError:
        pass
    request.session.pop("opk_import_pending_token", None)

    _log_action(
        request, "IMPORT OperationalKPI Excel",
        f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده — روند: {trend_points_written} نقطه، {trend_rows_skipped} ردیف رد‌شده",
    )
    messages.success(
        request,
        f"وارد کردن انجام شد: {created} شاخص جدید، {updated} شاخص به‌روزرسانی‌شده، {skipped} ردیف نامعتبر رد شد."
        + (f" داده‌ی روند: {trend_points_written} نقطه ثبت شد." if trend_points_written else ""),
    )
    return redirect("strategic:operational_kpis")


@login_required
def operational_kpi_import_cancel(request):
    token = request.session.get("opk_import_pending_token")
    if token:
        tmp_path = _opkpi_import_tmp_path(token)
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        request.session.pop("opk_import_pending_token", None)
    messages.info(request, "وارد کردن لغو شد؛ هیچ تغییری اعمال نشد.")
    return redirect("strategic:operational_kpis")


def _kpi_all_initiatives(kpi):
    """پروژه‌های مرتبط با یک شاخص عملیاتی: مستقیم + پروژه‌های شاخص(های) کلانی که از این شاخص ارتقا یافته‌اند.
    خروجی: فهرست (پروژه، via)؛ via خالی = مستقیم، وگرنه کد شاخص کلان."""
    found = {}
    for ini in kpi.initiatives.all():
        found[ini.pk] = (ini, "")
    for ck in kpi.promoted_to_company_kpis.all():
        for ini in ck.initiatives.all():
            if ini.pk not in found:
                found[ini.pk] = (ini, ck.code)
    return list(found.values())


def operational_kpi_trend_data(request, pk):
    """داده‌ی نمودار روند یک شاخص عملیاتی به‌صورت JSON — کاملاً جدا از هدف/عملکرد
    ماه جاری یا تجمعی سالانه؛ فقط از OperationalKPITrendPoint خوانده می‌شود.
    اگر سال درخواست نشده باشد، جدیدترین سالی که برایش داده وارد شده انتخاب می‌شود."""
    kpi = get_object_or_404(OperationalKPI, pk=pk)

    if kpi.is_confidential and not request.user.is_authenticated:
        return JsonResponse({"error": "این شاخص محرمانه است؛ برای مشاهده‌ی نمودار وارد سامانه شوید."}, status=403)

    years = list(
        OperationalKPITrendPoint.objects.filter(kpi=kpi)
        .order_by("-year").values_list("year", flat=True).distinct()
    )
    can_manage = request.user.is_superuser

    if not years:
        return JsonResponse({
            "kpi_code": kpi.code, "kpi_title": kpi.title, "unit": kpi.unit,
            "years": [], "selected_year": None, "months": [], "target": [], "actual": [], "project_starts": [],
            "can_manage": can_manage,
        })

    selected_year = request.GET.get("year") or years[0]
    if selected_year not in years:
        selected_year = years[0]

    month_labels = dict(OperationalKPITrendPoint.MONTH_CHOICES)
    points = {
        p.month: p for p in OperationalKPITrendPoint.objects.filter(kpi=kpi, year=selected_year)
    }

    # فقط تا آخرین ماهی که حداقل یکی از هدف/عملکرد مقدار دارد نمایش داده می‌شود
    # (نه لزوماً هر ۱۲ ماه) — ماه‌های خالیِ میان‌راه هم به‌صورت None می‌مانند تا
    # خط عملکرد دقیقاً همان‌جایی که داده تمام می‌شود، قطع شود (نه اینکه تا اسفند کشیده شود).
    last_month = 0
    for m in range(1, 13):
        p = points.get(m)
        if p and (p.target_value is not None or p.actual_value is not None):
            last_month = m

    months, month_numbers, target_vals, actual_vals = [], [], [], []
    for m in range(1, last_month + 1):
        p = points.get(m)
        months.append(month_labels[m])
        month_numbers.append(m)
        target_vals.append(p.target_value if p else None)
        actual_vals.append(p.actual_value if p else None)

    # پروژه/اقدام‌هایی که تاریخ شروعشون توی همین سالِ نمودار افتاده — برای نشون
    # دادن یک نشونه‌ی مخصوص روی خط «عملکرد»، دقیقاً توی ماهی که شروع شدن.
    project_starts_by_month = {}
    for ini, _via in _kpi_all_initiatives(kpi):
        if not ini.start_date:
            continue
        j_start = jdatetime.date.fromgregorian(date=ini.start_date)
        if str(j_start.year) != str(selected_year):
            continue
        project_starts_by_month.setdefault(j_start.month, []).append({
            "code": ini.code, "title": ini.title,
        })
    project_starts = [project_starts_by_month.get(m, []) for m in month_numbers]

    # گزارش‌های تحلیل ماهانه‌ی همین سال — برای نشانه‌ی روی نمودار (تولتیپ و کلیک)
    analysis_by_month = {
        r.month: r for r in KPIAnalysisReport.objects.filter(kpi=kpi, year=selected_year).prefetch_related("rows")
    }
    analysis = []
    for m in month_numbers:
        rep = analysis_by_month.get(m)
        if not rep:
            analysis.append(None)
            continue
        analysis.append({
            "rows": [
                {"cause": r.cause, "impact": (float(r.impact_percent) if r.impact_percent is not None else None),
                 "plan": r.improvement_plan, "effect": r.get_effect_time_display() if r.effect_time else ""}
                for r in rep.rows.all()
            ],
            "has_notes": bool(rep.notes),
        })

    return JsonResponse({
        "kpi_code": kpi.code, "kpi_title": kpi.title, "unit": kpi.unit,
        "years": years, "selected_year": selected_year,
        "months": months, "month_numbers": month_numbers,
        "target": target_vals, "actual": actual_vals,
        "project_starts": project_starts,
        "analysis": analysis,
        "can_manage": can_manage,
    })


# ---------------- گزارش تحلیل عملکرد ماهانه‌ی شاخص‌ها ----------------
# هیچ شرط درصدی برای ثبت گزارش وجود ندارد؛ برای هر شاخص و هر ماه می‌توان گزارش ثبت کرد.
# هدف/عملکرد هر ماه از OperationalKPITrendPoint و «ماه جاری» از خود ردیف شاخص خوانده می‌شود.

_KPI_ANALYSIS_DEFAULT_YEAR = "1405"


def _analysis_can_edit(user):
    return user.is_authenticated and user.has_perm("strategic.add_kpianalysisreport") \
        and user.has_perm("strategic.change_kpianalysisreport")


def _analysis_serialize_report(rep):
    return {
        "id": rep.pk, "notes": rep.notes,
        "rows": [
            {
                "cause": r.cause,
                "impact": (float(r.impact_percent) if r.impact_percent is not None else None),
                "plan": r.improvement_plan,
                "effect_time": r.effect_time,
                "effect_time_label": r.get_effect_time_display() if r.effect_time else "",
                "initiative_id": r.initiative_id,
                "initiative_label": (
                    f"{r.initiative.code + ' — ' if r.initiative.code else ''}{r.initiative.title}"
                    if r.initiative_id else ""
                ),
            }
            for r in rep.rows.all()
        ],
    }


def operational_kpi_analysis_data(request, pk):
    """JSON: گزارش‌های تحلیل ماهانه‌ی یک شاخص برای یک سال + هدف/عملکرد هر ماه از داده‌ی روند."""
    kpi = get_object_or_404(OperationalKPI, pk=pk)
    if kpi.is_confidential and not request.user.is_authenticated:
        return JsonResponse({"error": "این شاخص محرمانه است؛ برای مشاهده‌ی گزارش‌ها وارد سامانه شوید."}, status=403)

    reports_all = KPIAnalysisReport.objects.filter(kpi=kpi)
    trend_years = set(OperationalKPITrendPoint.objects.filter(kpi=kpi).values_list("year", flat=True))
    years = sorted(set(reports_all.values_list("year", flat=True)) | trend_years | {_KPI_ANALYSIS_DEFAULT_YEAR}, reverse=True)
    year = request.GET.get("year") or _KPI_ANALYSIS_DEFAULT_YEAR
    if year not in years:
        year = _KPI_ANALYSIS_DEFAULT_YEAR

    reports = {
        r.month: r for r in reports_all.filter(year=year).prefetch_related("rows__initiative")
    }
    points = {p.month: p for p in OperationalKPITrendPoint.objects.filter(kpi=kpi, year=year)}
    month_labels = dict(OperationalKPITrendPoint.MONTH_CHOICES)

    months = []
    for m in range(1, 13):
        p = points.get(m)
        rep = reports.get(m)
        months.append({
            "month": m, "label": month_labels[m],
            "target": (p.target if p else ""), "actual": (p.actual if p else ""),
            "report": _analysis_serialize_report(rep) if rep else None,
        })

    linked_ids = set(ini.pk for ini, _via in _kpi_all_initiatives(kpi))
    initiatives_linked, initiatives_other = [], []
    for ini in Initiative.objects.all().order_by("code", "title"):
        label = f"{ini.code + ' — ' if ini.code else ''}{ini.title}"
        (initiatives_linked if ini.pk in linked_ids else initiatives_other).append({"id": ini.pk, "label": label})

    return JsonResponse({
        "kpi_id": kpi.pk, "kpi_code": kpi.code, "kpi_title": kpi.title, "unit": kpi.unit,
        "owner": kpi.department,
        "current_month": {
            "target": kpi.target_month, "actual": kpi.actual_month, "progress": kpi.progress_month,
        },
        "years": years, "year": year, "months": months,
        "effect_times": [{"value": v, "label": l} for v, l in KPIAnalysisRow.EFFECT_TIME_CHOICES],
        "initiatives_linked": initiatives_linked, "initiatives_other": initiatives_other,
        "can_edit": _analysis_can_edit(request.user),
        "can_delete": request.user.is_authenticated and request.user.has_perm("strategic.delete_kpianalysisreport"),
    })


def _analysis_clean_rows(raw_rows):
    """ورودی خام ردیف‌ها (لیست دیکشنری) را اعتبارسنجی و پاک‌سازی می‌کند. خروجی: (rows, error)."""
    clean = []
    valid_times = {v for v, _ in KPIAnalysisRow.EFFECT_TIME_CHOICES}
    valid_inis = set(Initiative.objects.values_list("pk", flat=True))
    for i, r in enumerate(raw_rows or [], start=1):
        cause = str(r.get("cause") or "").strip()
        plan = str(r.get("plan") or "").strip()
        impact_raw = r.get("impact")
        effect = str(r.get("effect_time") or "").strip()
        ini = r.get("initiative_id")
        impact = None
        if impact_raw not in (None, ""):
            num = _parse_persian_number_view(impact_raw)
            if num is None or num < 0 or num > 100:
                return None, f"درصد تأثیرگذاری ردیف {i} باید عددی بین ۰ تا ۱۰۰ باشد."
            impact = round(num, 1)
        if effect and effect not in valid_times:
            return None, f"زمان اثرگذاری ردیف {i} نامعتبر است."
        try:
            ini = int(ini) if ini not in (None, "") else None
        except (TypeError, ValueError):
            ini = None
        if ini is not None and ini not in valid_inis:
            ini = None
        if not (cause or plan or impact is not None or effect or ini):
            continue
        clean.append(dict(cause=cause, impact_percent=impact, improvement_plan=plan,
                          effect_time=effect, initiative_id=ini, order=len(clean) + 1))
    return clean, None


def _parse_persian_number_view(v):
    from .models import _parse_persian_number
    if isinstance(v, (int, float)):
        return float(v)
    return _parse_persian_number(str(v).replace("%", "").replace("٪", ""))


@login_required
def operational_kpi_analysis_save(request, pk):
    """ثبت/ویرایش گزارش تحلیل یک ماه از یک شاخص (JSON). نیاز به مجوز بخش «تحلیل عملکرد ماهانه‌ی شاخص‌ها»."""
    if request.method != "POST":
        return JsonResponse({"error": "روش درخواست نامعتبر است."}, status=405)
    if not _analysis_can_edit(request.user):
        return JsonResponse({"error": "شما اجازه ثبت یا ویرایش گزارش تحلیل را ندارید."}, status=403)
    kpi = get_object_or_404(OperationalKPI, pk=pk)
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "داده‌ی ارسالی نامعتبر است."}, status=400)

    year = str(payload.get("year") or "").strip()
    try:
        month = int(payload.get("month"))
    except (TypeError, ValueError):
        month = 0
    if not re.fullmatch(r"\d{4}", year) or not 1 <= month <= 12:
        return JsonResponse({"error": "سال یا ماه نامعتبر است."}, status=400)

    rows, err = _analysis_clean_rows(payload.get("rows"))
    if err:
        return JsonResponse({"error": err}, status=400)
    notes = str(payload.get("notes") or "").strip()
    if not rows and not notes:
        return JsonResponse({"error": "حداقل یک ردیف یا توضیحات وارد کنید (برای حذف گزارش از دکمه‌ی «حذف گزارش» استفاده کنید)."}, status=400)

    from django.db import transaction
    with transaction.atomic():
        rep, created = KPIAnalysisReport.objects.get_or_create(kpi=kpi, year=year, month=month)
        rep.notes = notes
        rep.save()
        rep.rows.all().delete()
        KPIAnalysisRow.objects.bulk_create([KPIAnalysisRow(report=rep, **r) for r in rows])

    total = sum(float(r["impact_percent"]) for r in rows if r["impact_percent"] is not None)
    _log_action(request, "CREATE KPIAnalysisReport" if created else "UPDATE KPIAnalysisReport", f"{rep} — {len(rows)} ردیف")
    return JsonResponse({"ok": True, "created": created, "rows": len(rows), "impact_total": round(total, 1)})


@login_required
def operational_kpi_analysis_delete(request, pk):
    if request.method != "POST":
        return JsonResponse({"error": "روش درخواست نامعتبر است."}, status=405)
    if not request.user.has_perm("strategic.delete_kpianalysisreport"):
        return JsonResponse({"error": "شما اجازه حذف گزارش تحلیل را ندارید."}, status=403)
    kpi = get_object_or_404(OperationalKPI, pk=pk)
    year = (request.POST.get("year") or "").strip()
    try:
        month = int(request.POST.get("month"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "ماه نامعتبر است."}, status=400)
    qs = KPIAnalysisReport.objects.filter(kpi=kpi, year=year, month=month)
    label = ", ".join(str(r) for r in qs)
    deleted, _ = qs.delete()
    _log_action(request, "DELETE KPIAnalysisReport", label or f"{kpi.code} {year}/{month}")
    return JsonResponse({"ok": True, "deleted": deleted})


# ---- ورود گزارش‌های تحلیل ماهانه از یک فایل اکسل جداگانه ----
_AN_SHEET = "تحلیل ماهانه"
_AN_HEADERS = ["کد شاخص", "سال", "ماه", "شرح دلیل / عارضه", "درصد تأثیرگذاری",
               "برنامه بهبود", "زمان اثرگذاری", "کد پروژه (اختیاری)", "توضیحات"]
_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _an_norm(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).translate(_FA_DIGITS).replace("ي", "ی").replace("ك", "ک").strip()


def _an_import_tmp_path(token):
    tmp_dir = os.path.join(settings.BASE_DIR, "tmp_imports")
    os.makedirs(tmp_dir, exist_ok=True)
    return os.path.join(tmp_dir, f"kpian_{token}.xlsx")


def _parse_analysis_workbook(wb):
    """خروجی: (groups, errors). groups: {(kpi_code, year, month): {rows:[...], notes:str}}"""
    ws = wb[_AN_SHEET] if _AN_SHEET in wb.sheetnames else wb.worksheets[0]
    month_by_name = {_an_norm(l): n for n, l in OperationalKPITrendPoint.MONTH_CHOICES}
    time_by_label = {_an_norm(l): v for v, l in KPIAnalysisRow.EFFECT_TIME_CHOICES}
    time_by_label.update({v: v for v, _ in KPIAnalysisRow.EFFECT_TIME_CHOICES})
    ini_by_code = {i.code: i.pk for i in Initiative.objects.exclude(code="")}
    kpis = {k.code: k for k in OperationalKPI.objects.all()}
    groups, errors = {}, []
    for rn, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        row = list(row) + [None] * (9 - len(row))
        code, year, month_raw, cause, impact_raw, plan, eff_raw, ini_code, notes = [_an_norm(x) for x in row[:9]]
        if not any([code, year, month_raw, cause, impact_raw, plan, eff_raw, ini_code, notes]):
            continue
        if not code or code not in kpis:
            errors.append((rn, f"کد شاخص «{code or '—'}» در بانک شاخص‌ها نیست"))
            continue
        if not re.fullmatch(r"\d{4}", year):
            errors.append((rn, f"سال «{year}» نامعتبر است (مثلاً ۱۴۰۵)"))
            continue
        month = month_by_name.get(month_raw) or (int(month_raw) if month_raw.isdigit() and 1 <= int(month_raw) <= 12 else None)
        if not month:
            errors.append((rn, f"ماه «{month_raw}» نامعتبر است (نام ماه یا عدد ۱ تا ۱۲)"))
            continue
        impact = None
        if impact_raw:
            num = _parse_persian_number_view(impact_raw)
            if num is None or num < 0 or num > 100:
                errors.append((rn, f"درصد تأثیرگذاری «{impact_raw}» باید بین ۰ تا ۱۰۰ باشد"))
                continue
            impact = round(num, 1)
        effect = ""
        if eff_raw:
            effect = time_by_label.get(eff_raw)
            if effect is None:
                errors.append((rn, f"زمان اثرگذاری «{eff_raw}» در فهرست ثابت نیست"))
                continue
        ini = None
        if ini_code:
            ini = ini_by_code.get(ini_code)
            if ini is None:
                errors.append((rn, f"کد پروژه «{ini_code}» پیدا نشد"))
                continue
        g = groups.setdefault((code, year, month), {"rows": [], "notes": ""})
        if notes and not g["notes"]:
            g["notes"] = notes
        if cause or plan or impact is not None or effect or ini:
            g["rows"].append(dict(cause=cause, impact_percent=impact, improvement_plan=plan,
                                  effect_time=effect, initiative_id=ini))
    return groups, errors


def _analysis_import_diff(groups):
    month_labels = dict(OperationalKPITrendPoint.MONTH_CHOICES)
    kpis = {k.code: k for k in OperationalKPI.objects.all()}
    items = []
    for (code, year, month), g in sorted(groups.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])):
        existing = KPIAnalysisReport.objects.filter(kpi=kpis[code], year=year, month=month).first()
        items.append(dict(
            code=code, title=kpis[code].title, year=year, month_label=month_labels[month],
            rows=len(g["rows"]), notes=bool(g["notes"]),
            old_rows=(existing.rows.count() if existing else 0), is_new=existing is None,
        ))
    return items


@login_required
def operational_kpi_analysis_import(request):
    if not _analysis_can_edit(request.user):
        messages.error(request, "شما اجازه‌ی ورود گزارش‌های تحلیل از اکسل را ندارید.")
        return redirect("strategic:operational_kpis")
    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:operational_kpis")
    import openpyxl
    uploaded = request.FILES["excel_file"]
    file_bytes = uploaded.read()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        groups, errors = _parse_analysis_workbook(wb)
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً از فایل نمونه استفاده کنید.")
        return redirect("strategic:operational_kpis")
    if not groups:
        messages.error(request, "هیچ ردیف معتبری در فایل پیدا نشد." + (f" ({len(errors)} ردیف دارای خطا)" if errors else ""))
        return redirect("strategic:operational_kpis")

    old_token = request.session.get("kpian_import_pending_token")
    if old_token and os.path.exists(_an_import_tmp_path(old_token)):
        os.remove(_an_import_tmp_path(old_token))
    token = uuid.uuid4().hex
    with open(_an_import_tmp_path(token), "wb") as f:
        f.write(file_bytes)
    request.session["kpian_import_pending_token"] = token
    items = _analysis_import_diff(groups)
    return render(request, "strategic/kpi_analysis_import_preview.html", {
        "active_page": "operational_kpis", "token": token, "original_filename": uploaded.name,
        "items": items, "errors": errors,
        "new_count": sum(1 for i in items if i["is_new"]),
        "replace_count": sum(1 for i in items if not i["is_new"]),
        "total_rows": sum(i["rows"] for i in items),
    })


@login_required
def operational_kpi_analysis_import_apply(request):
    if not _analysis_can_edit(request.user):
        messages.error(request, "شما اجازه‌ی این عملیات را ندارید.")
        return redirect("strategic:operational_kpis")
    if request.method != "POST":
        return redirect("strategic:operational_kpis")
    token = request.POST.get("token", "")
    if not token or token != request.session.get("kpian_import_pending_token"):
        messages.error(request, "این پیش‌نمایش دیگر معتبر نیست. لطفاً دوباره فایل را انتخاب کنید.")
        return redirect("strategic:operational_kpis")
    path = _an_import_tmp_path(token)
    if not os.path.exists(path):
        messages.error(request, "فایل موقت پیدا نشد؛ دوباره فایل را وارد کنید.")
        return redirect("strategic:operational_kpis")
    import openpyxl
    from django.db import transaction
    with open(path, "rb") as f:
        wb = openpyxl.load_workbook(f, data_only=True)
    groups, errors = _parse_analysis_workbook(wb)
    kpis = {k.code: k for k in OperationalKPI.objects.all()}
    created = replaced = 0
    with transaction.atomic():
        for (code, year, month), g in groups.items():
            rep, was_created = KPIAnalysisReport.objects.get_or_create(kpi=kpis[code], year=year, month=month)
            if g["notes"]:
                rep.notes = g["notes"]
                rep.save()
            rep.rows.all().delete()
            KPIAnalysisRow.objects.bulk_create([
                KPIAnalysisRow(report=rep, order=i, **r) for i, r in enumerate(g["rows"], start=1)
            ])
            created += 1 if was_created else 0
            replaced += 0 if was_created else 1
    try:
        os.remove(path)
    except OSError:
        pass
    request.session.pop("kpian_import_pending_token", None)
    _log_action(request, "IMPORT KPIAnalysisReport Excel", f"{created} گزارش جدید، {replaced} جایگزین، {len(errors)} ردیف خطادار")
    messages.success(request, f"ورود گزارش‌های تحلیل انجام شد: {created} گزارش جدید، {replaced} گزارش جایگزین‌شده."
                              + (f" {len(errors)} ردیف خطادار نادیده گرفته شد." if errors else ""))
    return redirect("strategic:operational_kpis")


@login_required
def operational_kpi_analysis_import_cancel(request):
    token = request.session.get("kpian_import_pending_token")
    if token:
        if os.path.exists(_an_import_tmp_path(token)):
            os.remove(_an_import_tmp_path(token))
        request.session.pop("kpian_import_pending_token", None)
    messages.info(request, "ورود گزارش‌های تحلیل لغو شد؛ تغییری اعمال نشد.")
    return redirect("strategic:operational_kpis")


@login_required
def operational_kpi_analysis_export(request):
    """خروجی همه‌ی گزارش‌های تحلیل ماهانه با همان قالبِ فایل ورود؛ قابل ویرایش و ورود مجدد."""
    if not _analysis_can_edit(request.user):
        messages.error(request, "شما اجازه‌ی گرفتن خروجی تحلیل ماهانه را ندارید.")
        return redirect("strategic:operational_kpis")
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = _AN_SHEET
    ws.sheet_view.rightToLeft = True
    ws.append(_AN_HEADERS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="2E5C8A")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    month_labels = dict(OperationalKPITrendPoint.MONTH_CHOICES)
    reports = KPIAnalysisReport.objects.select_related("kpi").prefetch_related("rows__initiative").order_by("kpi__code", "year", "month")
    for rep in reports:
        rows = list(rep.rows.all())
        if not rows:
            ws.append([rep.kpi.code, rep.year, month_labels[rep.month], "", None, "", "", "", rep.notes])
            continue
        for i, r in enumerate(rows):
            ws.append([
                rep.kpi.code, rep.year, month_labels[rep.month], r.cause,
                (float(r.impact_percent) if r.impact_percent is not None else None),
                r.improvement_plan, (r.get_effect_time_display() if r.effect_time else ""),
                (r.initiative.code if r.initiative_id else ""), (rep.notes if i == 0 else ""),
            ])
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=True)
        row[1].number_format = "@"
    for col, w in zip("ABCDEFGHI", (14, 8, 10, 40, 14, 40, 14, 18, 36)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    # برگه‌ی خلاصه (فقط برای مشاهده؛ هنگام ورود مجدد نادیده گرفته می‌شود)
    sm = wb.create_sheet("خلاصه")
    sm.sheet_view.rightToLeft = True
    sm.append(["کد شاخص", "عنوان شاخص", "سال", "ماه‌های دارای گزارش", "تعداد دلیل/عارضه", "تعداد برنامه بهبود", "تعداد پروژه‌های مرتبط"])
    for c in sm[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="C97A2B")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    groups = {}
    for rep in reports:
        g = groups.setdefault((rep.kpi.code, rep.kpi.title, rep.year), {"months": 0, "cause": 0, "plan": 0, "proj": set()})
        g["months"] += 1
        for r in rep.rows.all():
            if (r.cause or "").strip():
                g["cause"] += 1
            if (r.improvement_plan or "").strip():
                g["plan"] += 1
            if r.initiative_id:
                g["proj"].add(r.initiative_id)
    for (code, title, year), g in sorted(groups.items()):
        sm.append([code, title, year, g["months"], g["cause"], g["plan"], len(g["proj"])])
    for row in sm.iter_rows(min_row=2):
        row[2].number_format = "@"
    for col, w in zip("ABCDEFG", (14, 46, 8, 16, 16, 16, 18)):
        sm.column_dimensions[col].width = w
    sm.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    _log_action(request, "EXPORT KPIAnalysisReport Excel", f"{reports.count()} گزارش")
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="kpi-analysis-export.xlsx"'
    return resp


@login_required
def operational_kpi_analysis_sample(request):
    """فایل نمونه‌ی اکسل برای ورود گزارش‌های تحلیل (با یک مثال شهریور ۱۴۰۵ و برگه‌ی راهنما)."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = _AN_SHEET
    ws.sheet_view.rightToLeft = True
    ws.append(_AN_HEADERS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="2E5C8A")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    k = OperationalKPI.objects.exclude(is_confidential=True).order_by("code").first()
    code = k.code if k else "PP-01-01"
    ws.append([code, "1405", "شهریور", "کمبود موجودی قطعه در انبار مرکزی", 60, "تأمین قطعات از تأمین‌کننده‌ی جایگزین", "سه ماه", "", "نمونه — این ردیف‌ها را پاک یا ویرایش کنید"])
    ws.append([code, "1405", "شهریور", "تأخیر در حمل", 40, "قرارداد حمل جدید", "یک ماه", "", ""])
    for col, w in zip("ABCDEFGHI", (14, 8, 10, 40, 14, 40, 14, 18, 36)):
        ws.column_dimensions[col].width = w
    g = wb.create_sheet("راهنما")
    g.sheet_view.rightToLeft = True
    for line in [
        "هر ردیف یک «دلیل/عارضه» است. چند ردیف با «کد شاخص + سال + ماه» یکسان، یک گزارش را می‌سازند.",
        "کد شاخص باید دقیقاً مطابق بانک شاخص‌های عملیاتی باشد.",
        "ماه: نام فارسی ماه (فروردین … اسفند) یا عدد ۱ تا ۱۲.",
        "درصد تأثیرگذاری: عدد ۰ تا ۱۰۰ (اختیاری). اگر مجموع ۱۰۰ نباشد فقط در صفحه‌ی گزارش هشدار داده می‌شود.",
        "زمان اثرگذاری فقط یکی از: " + "، ".join(l for _, l in KPIAnalysisRow.EFFECT_TIME_CHOICES),
        "کد پروژه (اختیاری): کد یک پروژه/اقدام ثبت‌شده در بخش پروژه‌ها.",
        "توضیحات: متن آزاد برای کل گزارش آن ماه (کافی است در یکی از ردیف‌های آن ماه نوشته شود).",
        "اگر برای همان شاخص و همان ماه قبلاً گزارشی ثبت شده باشد، ردیف‌های آن با ردیف‌های فایل جایگزین می‌شود (گزارش سایر ماه‌ها و شاخص‌ها دست‌نخورده می‌ماند).",
        "درصد تحقق، هدف و عملکرد در این فایل وارد نمی‌شوند؛ از داده‌ی روند ماهانه‌ی شاخص خوانده می‌شوند.",
    ]:
        g.append([line])
    g.column_dimensions["A"].width = 120
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="kpi-analysis-sample.xlsx"'
    return resp


def operational_kpi_trend_multi(request, pk):
    """داده‌ی روند «همه‌ی سال‌ها»ی یک شاخص عملیاتی، برای حالت «مقایسه‌ی چندسال» در
    پاپ‌آپ نمودار روند (هدف به‌صورت خطی، عملکرد به‌صورت ستونی، هر سال یک رنگ ثابت).
    برخلاف operational_kpi_trend_data، اینجا محور ماه همیشه کامل (۱۲ ماه، فروردین تا
    اسفند) برمی‌گردد تا سال‌های مختلف روی یک محور مشترک قابل مقایسه باشند؛ ماه‌های
    بعد از آخرین ماهی که برای آن سال داده ثبت شده، None می‌مانند (نه صفر) تا خط/ستون
    درست همان‌جا قطع شود."""
    kpi = get_object_or_404(OperationalKPI, pk=pk)

    if kpi.is_confidential and not request.user.is_authenticated:
        return JsonResponse({"error": "این شاخص محرمانه است؛ برای مشاهده‌ی نمودار وارد سامانه شوید."}, status=403)

    years = list(
        OperationalKPITrendPoint.objects.filter(kpi=kpi)
        .order_by("year").values_list("year", flat=True).distinct()
    )
    month_labels = dict(OperationalKPITrendPoint.MONTH_CHOICES)
    months = [month_labels[m] for m in range(1, 13)]

    series = {}
    for year in years:
        points = {p.month: p for p in OperationalKPITrendPoint.objects.filter(kpi=kpi, year=year)}
        last_month = 0
        for m in range(1, 13):
            p = points.get(m)
            if p and (p.target_value is not None or p.actual_value is not None):
                last_month = m
        target_vals, actual_vals = [], []
        for m in range(1, 13):
            p = points.get(m)
            if m <= last_month:
                target_vals.append(p.target_value if p else None)
                actual_vals.append(p.actual_value if p else None)
            else:
                target_vals.append(None)
                actual_vals.append(None)
        series[year] = {"target": target_vals, "actual": actual_vals}

    return JsonResponse({
        "kpi_code": kpi.code, "kpi_title": kpi.title, "unit": kpi.unit,
        "years": years, "months": months, "series": series,
    })


@login_required
def operational_kpi_trend_delete(request, pk):
    """حذف داده‌ی روند — یا یک نقطه‌ی مشخص (یک ماه از یک سال)، یا کل یک سال،
    برای یک شاخص. فقط مدیر سیستم؛ برای اصلاح مواردی که با اکسل اشتباه وارد
    شده‌اند، مستقیماً از همون پاپ‌آپ «نمودار روند» قابل استفاده است."""
    if not request.user.is_superuser:
        return JsonResponse({"error": "این عملیات فقط برای مدیر سیستم مجاز است."}, status=403)
    if request.method != "POST":
        return JsonResponse({"error": "روش درخواست نامعتبر است."}, status=405)

    kpi = get_object_or_404(OperationalKPI, pk=pk)
    year = (request.POST.get("year") or "").strip()
    month = (request.POST.get("month") or "").strip()
    if not year:
        return JsonResponse({"error": "سال مشخص نشده است."}, status=400)

    qs = OperationalKPITrendPoint.objects.filter(kpi=kpi, year=year)
    if month and month != "all":
        try:
            month_int = int(month)
        except ValueError:
            return JsonResponse({"error": "ماه نامعتبر است."}, status=400)
        qs = qs.filter(month=month_int)
        label = f"سال {year}"
    else:
        label = f"کل سال {year}"

    deleted_count, _ = qs.delete()
    _log_action(request, "DELETE OperationalKPITrendPoint", f"{kpi.code} — {label} — {deleted_count} نقطه")
    return JsonResponse({"ok": True, "deleted": deleted_count})


# ---------------- ورود/خروجی اکسل ماتریس اثر متقابل (فقط مدیر سیستم) ----------------

@login_required
def cross_impact_matrix_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:cross_impact_matrix")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    factors = list(CrossImpactFactor.objects.all().order_by("order"))
    links = {(l.from_factor_id, l.to_factor_id): l.score for l in CrossImpactLink.objects.all()}

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ماتریس اثر متقابل"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    diag_fill = PatternFill(start_color="D9D9D9", end_color="D9D9D9", fill_type="solid")

    ws.cell(row=1, column=1, value="عامل \\ عامل").fill = header_fill
    ws.cell(row=1, column=1).font = header_font
    for col, f in enumerate(factors, start=2):
        cell = ws.cell(row=1, column=col, value=f.text)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_i, f in enumerate(factors, start=2):
        cell = ws.cell(row=row_i, column=1, value=f.text)
        cell.fill = header_fill
        cell.font = header_font
        for col_i, g in enumerate(factors, start=2):
            if f.pk == g.pk:
                c = ws.cell(row=row_i, column=col_i, value="")
                c.fill = diag_fill
            else:
                ws.cell(row=row_i, column=col_i, value=links.get((f.pk, g.pk), 0))

    ws.column_dimensions["A"].width = 28
    for col in range(2, len(factors) + 2):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = 16

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT CrossImpactMatrix Excel", f"{len(factors)} عامل")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="matrice-asar-motaghabel.xlsx"'
    return response


@login_required
def cross_impact_matrix_import(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:cross_impact_matrix")

    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:cross_impact_matrix")

    import openpyxl

    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:cross_impact_matrix")

    factors_by_text = {f.text.strip(): f for f in CrossImpactFactor.objects.all()}

    header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
    col_factors = []
    for cell in header_row[1:]:
        text = str(cell).strip() if cell else ""
        col_factors.append(factors_by_text.get(text))

    updated, skipped_rows, skipped_cells = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        row_text = str(row[0]).strip() if row and row[0] else ""
        from_factor = factors_by_text.get(row_text)
        if not from_factor:
            skipped_rows += 1
            continue
        for col_idx, to_factor in enumerate(col_factors, start=1):
            if not to_factor or to_factor.pk == from_factor.pk:
                continue
            if col_idx >= len(row):
                continue
            val = row[col_idx]
            if val is None or val == "":
                continue
            try:
                score = int(val)
            except (TypeError, ValueError):
                skipped_cells += 1
                continue
            if score not in (0, 1, 2, 3):
                skipped_cells += 1
                continue
            CrossImpactLink.objects.update_or_create(
                from_factor=from_factor, to_factor=to_factor, defaults={"score": score},
            )
            updated += 1

    _log_action(request, "IMPORT CrossImpactMatrix Excel", f"{updated} خونه به‌روزرسانی شد")
    msg = f"وارد کردن انجام شد: {updated} خونه به‌روزرسانی شد."
    if skipped_rows:
        msg += f" {skipped_rows} ردیف (نام عامل ناشناخته) رد شد."
    if skipped_cells:
        msg += f" {skipped_cells} خونه (مقدار نامعتبر) رد شد."
    messages.success(request, msg)
    return redirect("strategic:cross_impact_matrix")


# ---------------- ورود/خروجی اکسل کامل مخزن ذینفعان ----------------

_STAKEHOLDER_EXCEL_HEADERS = [
    "شناسه (دست‌نزنید)", "واحد/مدیریت", "نام ذینفع", "درون سازمانی (بله/خیر)", "برون سازمانی (بله/خیر)", "کانال ارتباطی",
    "نیاز/انتظار ذینفع", "نوع: نیاز (بله/خیر)", "نوع: انتظار (بله/خیر)",
    "ریسک", "احتمال وقوع ریسک", "شدت ریسک", "قابلیت تشخیص ریسک", "عدد ریسک",
    "فرصت", "امتیاز اهمیت فرصت", "امتیاز تأثیر فرصت", "عدد فرصت",
    "اقدام تعریف‌شده", "حوزه", "وضعیت رسیدگی",
]


@login_required
def stakeholder_export(request):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "مخزن ذینفعان"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_STAKEHOLDER_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    status_fa = dict(Stakeholder.STATUS_CHOICES)
    for row_i, s in enumerate(Stakeholder.objects.all(), start=2):
        values = [
            s.pk, s.department, s.name, "بله" if s.is_internal else "", "بله" if s.is_external else "", s.channel, s.need,
            "بله" if s.need_flag else "", "بله" if s.expectation_flag else "",
            s.risk_text, s.risk_occurrence, s.risk_severity, s.risk_detection, s.risk_score,
            s.opportunity_text, s.opportunity_importance, s.opportunity_impact, s.opportunity_score,
            s.action, s.domain, status_fa.get(s.status, s.status),
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [12, 22, 26, 14, 14, 20, 30, 10, 10, 26, 10, 10, 10, 10, 30, 10, 10, 10, 30, 16, 14]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT Stakeholder Excel", f"{Stakeholder.objects.count()} ردیف")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="makhzan-zinofan.xlsx"'
    return response


@login_required
def stakeholder_import(request):
    if not _has_perm(request, "strategic.add_stakeholder"):
        return redirect("strategic:stakeholders")

    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:stakeholders")

    import openpyxl

    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:stakeholders")

    status_by_fa = {v: k for k, v in Stakeholder.STATUS_CHOICES}

    def _s(v):
        return "" if v is None else str(v).strip()

    def _i(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    created, updated, skipped = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not (row[2] if len(row) > 2 else None):
            skipped += 1
            continue
        record_id = _i(row[0]) if len(row) > 0 else None
        department = _s(row[1])
        name = _s(row[2])
        defaults = dict(
            department=department, name=name,
            is_internal=_s(row[3]).startswith("بل") if len(row) > 3 else False,
            is_external=_s(row[4]).startswith("بل") if len(row) > 4 else False,
            channel=_s(row[5]) if len(row) > 5 else "",
            need=_s(row[6]) if len(row) > 6 else "",
            need_flag=_s(row[7]).startswith("بل") if len(row) > 7 else False,
            expectation_flag=_s(row[8]).startswith("بل") if len(row) > 8 else False,
            risk_text=_s(row[9]) if len(row) > 9 else "",
            risk_occurrence=_i(row[10]) if len(row) > 10 else None,
            risk_severity=_i(row[11]) if len(row) > 11 else None,
            risk_detection=_i(row[12]) if len(row) > 12 else None,
            risk_score=_i(row[13]) if len(row) > 13 else None,
            opportunity_text=_s(row[14]) if len(row) > 14 else "",
            opportunity_importance=_i(row[15]) if len(row) > 15 else None,
            opportunity_impact=_i(row[16]) if len(row) > 16 else None,
            opportunity_score=_i(row[17]) if len(row) > 17 else None,
            action=_s(row[18]) if len(row) > 18 else "",
            domain=_s(row[19]) if len(row) > 19 else "",
            status=status_by_fa.get(_s(row[20]), "open") if len(row) > 20 else "open",
        )
        # شناسه‌ی صریح (ستون اول) — قطعی‌ترین راه تطبیق: اگه پر بود، همون رکورد
        # دقیق به‌روزرسانی می‌شه (ارتباطات دست‌نخورده)؛ اگه خالی بود، یعنی ردیف
        # جدیده و رکورد تازه ساخته می‌شه (حتی اگه نام/واحدش با رکورد دیگه‌ای یکی باشه)
        existing = Stakeholder.objects.filter(pk=record_id).first() if record_id else None
        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            updated += 1
        else:
            Stakeholder.objects.create(**defaults)
            created += 1

    _log_action(request, "IMPORT Stakeholder Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(request, f"وارد کردن انجام شد: {created} ذینفع جدید، {updated} به‌روزرسانی‌شده. {skipped} ردیف نامعتبر رد شد. ارتباطات موجود (پروژه، Porter و...) دست‌نخورده باقی ماندند.")
    return redirect("strategic:stakeholders")


# ---------------- بانک الزامات قانونی ----------------

@guest_gate('legal_requirements')
def legal_requirements(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_legalrequirement" if obj_id else "strategic.add_legalrequirement"
        if _has_perm(request, perm):
            instance = get_object_or_404(LegalRequirement, pk=obj_id) if obj_id else None
            form = LegalRequirementForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE LegalRequirement" if obj_id else "CREATE LegalRequirement", str(form.instance))
                return redirect("strategic:legal_requirements")
        else:
            form = LegalRequirementForm()
    else:
        form = LegalRequirementForm()

    items = LegalRequirement.objects.all().select_related("related_pestel")
    q = request.GET.get("q", "").strip()
    dept = request.GET.get("dept", "").strip()
    if q:
        items = items.filter(
            Q(title__icontains=q) | Q(source__icontains=q) | Q(risk_text__icontains=q) | Q(opportunity_text__icontains=q)
        )
    if dept:
        items = items.filter(department=dept)

    all_items = list(LegalRequirement.objects.all())
    departments = sorted({i.department for i in all_items if i.department})

    total = len(all_items)
    legal_n = sum(1 for i in all_items if i.is_legal)
    org_n = sum(1 for i in all_items if i.is_organizational)
    internal_n = sum(1 for i in all_items if i.is_internal)
    external_n = sum(1 for i in all_items if i.is_external)
    with_risk_n = sum(1 for i in all_items if i.risk_text)
    with_opp_n = sum(1 for i in all_items if i.opportunity_text)
    linked_pestel_n = sum(1 for i in all_items if i.related_pestel_id)

    def pct(part, whole):
        return round(part / whole * 100) if whole else 0

    lo_sum = max(legal_n + org_n, 1)
    ie_sum = max(internal_n + external_n, 1)

    summary = {
        "total": total,
        "legal": legal_n, "organizational": org_n,
        "legal_pct": round(legal_n / lo_sum * 100), "org_pct": round(org_n / lo_sum * 100),
        "internal": internal_n, "external": external_n,
        "internal_pct": round(internal_n / ie_sum * 100), "external_pct": round(external_n / ie_sum * 100),
        "with_risk": with_risk_n, "with_risk_pct": pct(with_risk_n, total),
        "with_opportunity": with_opp_n, "with_opportunity_pct": pct(with_opp_n, total),
        "linked_pestel": linked_pestel_n, "linked_pestel_pct": pct(linked_pestel_n, total),
    }

    return render(request, "strategic/legal_requirements.html", {
        "active_page": "legal_requirements", "items": items, "form": form, "q": q, "dept": dept,
        "departments": departments, "total_count": total, "summary": summary,
    })


@login_required
def legal_requirement_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_legalrequirement"):
        obj = get_object_or_404(LegalRequirement, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE LegalRequirement", label)
    return redirect("strategic:legal_requirements")


_LEGAL_EXCEL_HEADERS = [
    "شناسه (دست‌نزنید)", "الزامات قانونی و سازمانی", "مأخذ الزام", "قانونی (بله/خیر)", "سازمانی (بله/خیر)",
    "درون سازمانی (بله/خیر)", "برون سازمانی (بله/خیر)", "تاریخ ویرایش الزام",
    "مستندات داخلی مرتبط", "محل کاربرد", "ریسک", "فرصت", "توضیحات", "نام مدیریت/معاونت",
]


@login_required
def legal_requirement_export(request):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "بانک الزامات قانونی"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_LEGAL_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_i, r in enumerate(LegalRequirement.objects.all(), start=2):
        values = [
            r.pk, r.title, r.source, "بله" if r.is_legal else "", "بله" if r.is_organizational else "",
            "بله" if r.is_internal else "", "بله" if r.is_external else "",
            r.revision_date, r.related_documents, r.scope, r.risk_text, r.opportunity_text,
            r.notes, r.department,
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [12, 34, 20, 12, 12, 14, 14, 16, 28, 20, 28, 28, 24, 22]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT LegalRequirement Excel", f"{LegalRequirement.objects.count()} ردیف")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="bank-elzamat-ghanooni.xlsx"'
    return response


@login_required
def legal_requirement_import(request):
    if not _has_perm(request, "strategic.add_legalrequirement"):
        return redirect("strategic:legal_requirements")

    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:legal_requirements")

    import openpyxl

    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:legal_requirements")

    def _s(v):
        v = "" if v is None else str(v).strip()
        return "" if v == "-" else v

    def _i(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    created, updated, skipped = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not (row[1] if len(row) > 1 else None):
            skipped += 1
            continue
        record_id = _i(row[0]) if len(row) > 0 else None
        title = _s(row[1])
        source = _s(row[2]) if len(row) > 2 else ""
        defaults = dict(
            title=title, source=source,
            is_legal=_s(row[3]).startswith("بل") if len(row) > 3 else False,
            is_organizational=_s(row[4]).startswith("بل") if len(row) > 4 else False,
            is_internal=_s(row[5]).startswith("بل") if len(row) > 5 else False,
            is_external=_s(row[6]).startswith("بل") if len(row) > 6 else False,
            revision_date=_s(row[7]) if len(row) > 7 else "",
            related_documents=_s(row[8]) if len(row) > 8 else "",
            scope=_s(row[9]) if len(row) > 9 else "",
            risk_text=_s(row[10]) if len(row) > 10 else "",
            opportunity_text=_s(row[11]) if len(row) > 11 else "",
            notes=_s(row[12]) if len(row) > 12 else "",
            department=_s(row[13]) if len(row) > 13 else "",
        )
        # شناسه‌ی صریح (ستون اول) — قطعی‌ترین راه تطبیق: اگه پر بود، همون رکورد
        # دقیق به‌روزرسانی می‌شه (ارتباط با PESTEL دست‌نخورده)؛ اگه خالی بود، جدید ساخته می‌شه
        existing = LegalRequirement.objects.filter(pk=record_id).first() if record_id else None
        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            updated += 1
        else:
            LegalRequirement.objects.create(**defaults)
            created += 1

    _log_action(request, "IMPORT LegalRequirement Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(request, f"وارد کردن انجام شد: {created} الزام جدید، {updated} به‌روزرسانی‌شده. {skipped} ردیف نامعتبر رد شد. ارتباط با عوامل PESTEL موجود دست‌نخورده باقی ماند.")
    return redirect("strategic:legal_requirements")


# ---------------- بانک عوامل محیطی ----------------

@guest_gate('environmental_factors')
def environmental_factors(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_environmentalfactor" if obj_id else "strategic.add_environmentalfactor"
        if _has_perm(request, perm):
            instance = get_object_or_404(EnvironmentalFactor, pk=obj_id) if obj_id else None
            form = EnvironmentalFactorForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE EnvironmentalFactor" if obj_id else "CREATE EnvironmentalFactor", str(form.instance))
                return redirect("strategic:environmental_factors")
        else:
            form = EnvironmentalFactorForm()
    else:
        form = EnvironmentalFactorForm()

    items = EnvironmentalFactor.objects.all()
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("cat", "").strip()
    if q:
        items = items.filter(
            Q(factor_text__icontains=q) | Q(category__icontains=q) | Q(detail__icontains=q) | Q(effect_type__icontains=q)
        )
    if cat:
        items = items.filter(category=cat)

    all_items = list(EnvironmentalFactor.objects.all())
    categories = sorted({i.category for i in all_items if i.category})

    category_order = {
        "عوامل سیاسی": 1, "عوامل اقتصادی": 2, "عوامل اجتماعی": 3,
        "عوامل فناوری و تکنولوژی": 4, "عوامل زیست محیطی": 5,
        "قوانین و الزامات": 6, "عوامل قوانین و الزامات": 6,
        "قدرت رقبای موجود": 11, "قدرت چانه زنی خریداران": 12,
        "قدرت چانه زنی تامین کنندگان": 13, "تهدید تازه واردان به صنعت بازرگانی قطعات و ارائه خدمات": 14,
        "تهدید قطعات و خدمات جایگزین": 15,
    }
    items = sorted(items, key=lambda i: (category_order.get(i.category, 99), -(i.avg_score or 0), i.order))

    return render(request, "strategic/environmental_factors.html", {
        "active_page": "environmental_factors", "items": items, "form": form, "q": q, "cat": cat,
        "categories": categories, "total_count": len(all_items),
    })


@login_required
def environmental_factor_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_environmentalfactor"):
        obj = get_object_or_404(EnvironmentalFactor, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE EnvironmentalFactor", label)
    return redirect("strategic:environmental_factors")


_ENV_FACTOR_EXCEL_HEADERS = [
    "شناسه (دست‌نزنید)", "ردیف", "دسته‌بندی محیط", "شرح عامل تأثیرگذار", "توضیح تفصیلی", "نوع اثر", "راهنمای امتیازدهی",
    "میانگین امتیاز", "فراوانی اثر بالا (۷-۸)", "فراوانی اثر بسیار بالا (۹-۱۰)", "جمع فراوانی اثرهای بالا",
]


@login_required
def environmental_factor_export(request):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "بانک عوامل محیطی"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_ENV_FACTOR_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_i, r in enumerate(EnvironmentalFactor.objects.all().order_by("-avg_score", "order"), start=2):
        values = [
            r.pk, r.order, r.category, r.factor_text, r.detail, r.effect_type, r.scoring_guide,
            float(r.avg_score) if r.avg_score is not None else None,
            r.freq_high, r.freq_very_high, r.freq_total,
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [12, 8, 22, 34, 40, 14, 26, 12, 12, 14, 14]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT EnvironmentalFactor Excel", f"{EnvironmentalFactor.objects.count()} ردیف")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="bank-avamel-mohiti.xlsx"'
    return response


@login_required
def environmental_factor_import(request):
    if not _has_perm(request, "strategic.add_environmentalfactor"):
        return redirect("strategic:environmental_factors")

    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:environmental_factors")

    import openpyxl

    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:environmental_factors")

    def _s(v):
        return "" if v is None else str(v).strip()

    def _i(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    created, updated, skipped = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not (row[3] if len(row) > 3 else None):
            skipped += 1
            continue
        record_id = _i(row[0]) if len(row) > 0 else None
        defaults = dict(
            order=_i(row[1]) or 0,
            category=_s(row[2]) if len(row) > 2 else "",
            factor_text=_s(row[3]),
            detail=_s(row[4]) if len(row) > 4 else "",
            effect_type=_s(row[5]) if len(row) > 5 else "",
            scoring_guide=_s(row[6]) if len(row) > 6 else "",
            avg_score=_f(row[7]) if len(row) > 7 else None,
            freq_high=_i(row[8]) if len(row) > 8 else None,
            freq_very_high=_i(row[9]) if len(row) > 9 else None,
            freq_total=_i(row[10]) if len(row) > 10 else None,
        )
        # شناسه‌ی صریح (ستون اول) — قطعی‌ترین راه تطبیق: اگه پر بود، همون رکورد
        # دقیق به‌روزرسانی می‌شه (ارتباط با PESTEL/Porter دست‌نخورده)؛ اگه خالی بود، جدید ساخته می‌شه
        existing = EnvironmentalFactor.objects.filter(pk=record_id).first() if record_id else None
        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            updated += 1
        else:
            EnvironmentalFactor.objects.create(**defaults)
            created += 1

    _log_action(request, "IMPORT EnvironmentalFactor Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(request, f"وارد کردن انجام شد: {created} عامل جدید، {updated} به‌روزرسانی‌شده. {skipped} ردیف نامعتبر رد شد. ارتباط با عوامل PESTEL/Porter موجود دست‌نخورده باقی ماند.")
    return redirect("strategic:environmental_factors")


# ---------------- خروجی اکسل جامع نقشه استراتژیک (۴ شیت، هر کسب‌وکار جدا) ----------------

def _kpi_pct_color(pct):
    if pct is None:
        return None
    if pct < 80:
        return "red"
    if pct < 90:
        return "yellow"
    return "green"


def _objective_kpi_entries(o):
    """لیست شاخص‌های وصل به یک هدف (کلان + اختصاصی + عملیاتی) با کد/نام/هدف/عملکرد/درصد/وزن.
    شاخص‌های اختصاصی (StrategicKPI) وزن ندارند و همیشه وزن ۱۰۰ در نظر گرفته می‌شوند."""
    entries = []
    kpi_weights = {w.kpi_id: w.weight for w in ObjectiveKPIWeight.objects.filter(objective=o)}
    opkpi_weights = {w.kpi_id: w.weight for w in ObjectiveOperationalKPIWeight.objects.filter(objective=o)}
    for k in o.linked_kpis.all():
        entries.append({
            "code": k.code, "name": k.name, "target": k.target_1405, "actual": k.actual_1405,
            "pct": k.manual_progress_value, "weight": kpi_weights.get(k.pk, 100),
        })
    for k in o.kpis.all():
        entries.append({
            "code": "", "name": k.name, "target": k.target, "actual": k.actual,
            "pct": k.progress_pct, "weight": 100,
        })
    for k in o.linked_operational_kpis.all():
        entries.append({
            "code": k.code, "name": k.title, "target": k.target_1405, "actual": k.actual_1405,
            "pct": k.manual_progress_value, "weight": opkpi_weights.get(k.pk, 100),
        })
    return entries


def _objective_overall_pct(entries):
    """میانگین وزن‌دار درصد تحقق شاخص‌های یک هدف. اگر همه‌ی وزن‌ها صفر یا خالی باشند
    (مورد نادر)، به میانگین ساده برمی‌گردد تا هیچ‌وقت تقسیم بر صفر رخ ندهد."""
    scored = [e for e in entries if e["pct"] is not None]
    if not scored:
        return None
    weight_total = sum(e.get("weight", 100) or 0 for e in scored)
    if weight_total <= 0:
        return round(sum(e["pct"] for e in scored) / len(scored))
    weighted_sum = sum(e["pct"] * (e.get("weight", 100) or 0) for e in scored)
    return round(weighted_sum / weight_total)


def _objective_swot_items(o):
    return list(o.source_tows.source_items.all()) if o.source_tows_id else []


@login_required
def stratmap_export_excel(request):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.formatting.rule import DataBarRule
    from openpyxl.utils import get_column_letter

    business_units = list(BusinessUnit.objects.all())
    bu_id = request.GET.get("bu")
    current_bu = None
    if bu_id:
        current_bu = next((b for b in business_units if str(b.pk) == str(bu_id)), None)
    if not current_bu and business_units:
        current_bu = business_units[0]
    if not current_bu:
        messages.error(request, "هیچ کسب‌وکاری برای خروجی وجود ندارد.")
        return redirect("strategic:stratmap")

    objectives = list(
        StrategicObjective.objects.filter(business_unit=current_bu)
        .select_related("theme", "source_tows")
        .prefetch_related("feeds_into", "fed_by", "linked_kpis", "linked_operational_kpis", "functional_strategies__linked_operational_kpis", "kpis", "source_tows__source_items")
    )

    HEADER_FILL = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    HEADER_FONT = Font(color="FFFFFF", bold=True, size=10.5)
    WRAP = Alignment(horizontal="right", vertical="top", wrap_text=True)
    CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
    THIN = Side(style="thin", color="D9D9D9")
    BORDER = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
    GREEN_FILL = PatternFill(start_color="D9EAD9", end_color="D9EAD9", fill_type="solid")
    YELLOW_FILL = PatternFill(start_color="FCE8B2", end_color="FCE8B2", fill_type="solid")
    RED_FILL = PatternFill(start_color="F4CCCC", end_color="F4CCCC", fill_type="solid")
    PCT_FILL = {"green": GREEN_FILL, "yellow": YELLOW_FILL, "red": RED_FILL}
    STATUS_EMOJI = {"green": "🟢 مطلوب", "yellow": "🟡 نیازمند توجه", "red": "🔴 بحرانی"}

    def style_header_row(ws, row, ncols):
        for c in range(1, ncols + 1):
            cell = ws.cell(row=row, column=c)
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = CENTER
            cell.border = BORDER

    wb = openpyxl.Workbook()

    # ============= شیت ۱: داشبورد استراتژیک =============
    ws1 = wb.active
    ws1.title = "داشبورد استراتژیک"
    ws1.sheet_view.rightToLeft = True
    ws1.cell(row=1, column=1, value=f"داشبورد استراتژیک — {current_bu.name}").font = Font(bold=True, size=14)
    ws1.merge_cells("A1:F1")

    headers1 = ["منظر", "تعداد اهداف", "تحقق میانگین", "سبز", "زرد", "قرمز"]
    for c, h in enumerate(headers1, start=1):
        ws1.cell(row=3, column=c, value=h)
    style_header_row(ws1, 3, len(headers1))

    persp_map = [("financial", "مالی"), ("customer", "مشتری"), ("process", "فرآیند"), ("learning", "یادگیری و رشد")]
    row = 4
    for p_key, p_label in persp_map:
        p_objs = [o for o in objectives if o.perspective == p_key]
        pcts = []
        g = y = r = 0
        for o in p_objs:
            entries = _objective_kpi_entries(o)
            pct = _objective_overall_pct(entries)
            if pct is not None:
                pcts.append(pct)
                color = _kpi_pct_color(pct)
                if color == "green":
                    g += 1
                elif color == "yellow":
                    y += 1
                else:
                    r += 1
        avg_pct = round(sum(pcts) / len(pcts)) if pcts else None
        ws1.cell(row=row, column=1, value=p_label)
        ws1.cell(row=row, column=2, value=len(p_objs))
        ws1.cell(row=row, column=3, value=(f"{avg_pct}%" if avg_pct is not None else "—"))
        ws1.cell(row=row, column=4, value=g)
        ws1.cell(row=row, column=5, value=y)
        ws1.cell(row=row, column=6, value=r)
        for c in range(1, 7):
            ws1.cell(row=row, column=c).border = BORDER
            ws1.cell(row=row, column=c).alignment = CENTER
        row += 1

    row += 2
    ws1.cell(row=row, column=1, value="خلاصه کلی").font = Font(bold=True, size=12)
    row += 1
    summary_rows = [
        ("تعداد اهداف استراتژیک", len(objectives)),
        ("تعداد راهبردهای TOWS", sum(1 for o in objectives if o.source_tows_id)),
        ("تعداد شاخص‌های وصل‌شده (مشترک+اختصاصی)", sum(len(_objective_kpi_entries(o)) for o in objectives)),
        ("تعداد پروژه‌های تحول", Initiative.objects.filter(business_unit=current_bu).count()),
        ("تعداد ریسک‌های وصل به این کسب‌وکار", Risk.objects.filter(linked_objective__business_unit=current_bu).distinct().count()),
    ]
    for label, val in summary_rows:
        ws1.cell(row=row, column=1, value=label).font = Font(bold=True)
        ws1.cell(row=row, column=2, value=val)
        row += 1

    for col, w in zip("ABCDEF", [22, 14, 14, 8, 8, 8]):
        ws1.column_dimensions[col].width = w

    # ============= شیت ۲: نقشه استراتژیک =============
    ws2 = wb.create_sheet("نقشه استراتژیک")
    ws2.sheet_view.rightToLeft = True
    headers2 = ["کد", "هدف استراتژیک", "منظر", "محور", "KPIها", "تحقق", "وضعیت", "TOWS", "SWOT", "اهداف مرتبط", "منشأ تحلیل"]
    for c, h in enumerate(headers2, start=1):
        ws2.cell(row=1, column=c, value=h)
    style_header_row(ws2, 1, len(headers2))
    ws2.freeze_panes = "A2"

    PERSP_LABEL = dict(StrategicObjective.PERSPECTIVE_CHOICES)
    r = 2
    for o in objectives:
        entries = _objective_kpi_entries(o)
        overall_pct = _objective_overall_pct(entries)
        color = _kpi_pct_color(overall_pct)

        kpi_lines = []
        for e in entries:
            label = f"{e['code']} {e['name']}".strip() if e["code"] else e["name"]
            pct_txt = f"{e['pct']}%" if e["pct"] is not None else "—"
            kpi_lines.append(f"{label}\nهدف:{e['target'] or '—'}  عملکرد:{e['actual'] or '—'}  تحقق:{pct_txt}")
        kpi_cell = "\n\n".join(kpi_lines) if kpi_lines else "—"

        tows_cell = f"{o.source_tows.get_category_display()}\n{o.source_tows.text}" if o.source_tows_id else "—"

        swot_items = _objective_swot_items(o)
        swot_groups = {}
        for it in swot_items:
            swot_groups.setdefault(it.category, []).append(it)
        swot_lines = []
        cat_label = {"s": "قوت‌ها", "w": "ضعف‌ها", "o": "فرصت‌ها", "t": "تهدیدها"}
        for cat in ["s", "o", "w", "t"]:
            if cat in swot_groups:
                for it in swot_groups[cat]:
                    swot_lines.append(f"{it.category.upper()}: {it.text}")
        swot_cell = "\n".join(swot_lines) if swot_lines else "—"

        conn_lines = []
        for t in o.feeds_into.all():
            conn_lines.append(f"→ {t.code}\n{t.title}")
        for f in o.fed_by.all():
            conn_lines.append(f"← {f.code}\n{f.title}")
        conn_cell = "\n\n".join(conn_lines) if conn_lines else "—"

        source_lines = []
        for it in swot_items:
            if it.source_label:
                source_lines.append(it.source_label)
        source_cell = "\n".join(source_lines) if source_lines else "—"

        ws2.cell(row=r, column=1, value=o.code)
        ws2.cell(row=r, column=2, value=o.title)
        ws2.cell(row=r, column=3, value=PERSP_LABEL.get(o.perspective, o.perspective))
        ws2.cell(row=r, column=4, value=o.theme.name if o.theme_id else "—")
        ws2.cell(row=r, column=5, value=kpi_cell)
        pct_cell = ws2.cell(row=r, column=6, value=(overall_pct / 100 if overall_pct is not None else None))
        pct_cell.number_format = "0%"
        ws2.cell(row=r, column=7, value=STATUS_EMOJI.get(color, "—"))
        ws2.cell(row=r, column=8, value=tows_cell)
        ws2.cell(row=r, column=9, value=swot_cell)
        ws2.cell(row=r, column=10, value=conn_cell)
        ws2.cell(row=r, column=11, value=source_cell)

        for c in range(1, 12):
            cell = ws2.cell(row=r, column=c)
            cell.alignment = WRAP
            cell.border = BORDER
        if color:
            ws2.cell(row=r, column=7).fill = PCT_FILL[color]
        r += 1

    widths2 = [8, 26, 10, 14, 34, 9, 15, 26, 30, 26, 26]
    for i, w in enumerate(widths2, start=1):
        ws2.column_dimensions[get_column_letter(i)].width = w
    for rr in range(2, r):
        ws2.row_dimensions[rr].height = 70

    if r > 2:
        databar = DataBarRule(start_type="num", start_value=0, end_type="num", end_value=1, color="3E7A52")
        ws2.conditional_formatting.add(f"F2:F{r-1}", databar)

    # ============= شیت ۳: Strategic Traceability =============
    ws3 = wb.create_sheet("Strategic Traceability")
    ws3.sheet_view.rightToLeft = True
    headers3 = ["کد", "هدف", "TOWS", "SWOT", "منشأ SWOT", "KPI"]
    for c, h in enumerate(headers3, start=1):
        ws3.cell(row=1, column=c, value=h)
    style_header_row(ws3, 1, len(headers3))
    ws3.freeze_panes = "A2"

    r = 2
    for o in objectives:
        tows_cell = f"{o.source_tows.get_category_display()}\n{o.source_tows.text[:120]}" if o.source_tows_id else "—"
        swot_items = _objective_swot_items(o)
        swot_cell = "\n".join(f"{it.category.upper()}: {it.text}" for it in swot_items) if swot_items else "—"
        source_cell = "\n".join(it.source_label for it in swot_items if it.source_label) if swot_items else "—"
        entries = _objective_kpi_entries(o)
        kpi_cell = "\n".join(
            f"{(e['code'] + ' ' if e['code'] else '')}{e['name']} — {e['pct']}%" if e["pct"] is not None
            else f"{(e['code'] + ' ' if e['code'] else '')}{e['name']}"
            for e in entries
        ) if entries else "—"

        ws3.cell(row=r, column=1, value=o.code)
        ws3.cell(row=r, column=2, value=o.title)
        ws3.cell(row=r, column=3, value=tows_cell)
        ws3.cell(row=r, column=4, value=swot_cell)
        ws3.cell(row=r, column=5, value=source_cell)
        ws3.cell(row=r, column=6, value=kpi_cell)
        for c in range(1, 7):
            cell = ws3.cell(row=r, column=c)
            cell.alignment = WRAP
            cell.border = BORDER
        r += 1

    widths3 = [8, 26, 30, 30, 26, 26]
    for i, w in enumerate(widths3, start=1):
        ws3.column_dimensions[get_column_letter(i)].width = w
    for rr in range(2, r):
        ws3.row_dimensions[rr].height = 80

    # ============= شیت ۴: همه KPIهای مرتبط با این کسب‌وکار =============
    ws4 = wb.create_sheet("همه KPIها")
    ws4.sheet_view.rightToLeft = True
    headers4 = ["کد", "شاخص", "نوع", "هدف", "عملکرد", "تحقق", "اهداف مرتبط", "SWOT مرتبط (از طریق اهداف)"]
    for c, h in enumerate(headers4, start=1):
        ws4.cell(row=1, column=c, value=h)
    style_header_row(ws4, 1, len(headers4))
    ws4.freeze_panes = "A2"

    # جمع‌آوری منحصربه‌فرد شاخص‌های مشترک، اختصاصی، و عملیاتی مرتبط با اهداف این کسب‌وکار
    shared_map = {}   # kpi_pk -> {"kpi": obj, "objectives": [o,...]}
    operational_map = {}  # kpi_pk -> {"kpi": obj, "objectives": [o,...]}
    custom_list = []  # list of (StrategicKPI, objective)
    for o in objectives:
        for k in o.linked_kpis.all():
            shared_map.setdefault(k.pk, {"kpi": k, "objectives": []})
            shared_map[k.pk]["objectives"].append(o)
        for k in o.linked_operational_kpis.all():
            operational_map.setdefault(k.pk, {"kpi": k, "objectives": []})
            operational_map[k.pk]["objectives"].append(o)
        for k in o.kpis.all():
            custom_list.append((k, o))

    r = 2
    for entry in shared_map.values():
        k = entry["kpi"]
        objs = entry["objectives"]
        pct = k.manual_progress_value
        color = _kpi_pct_color(pct)
        obj_cell = "\n".join(f"{o.code} — {o.title}" for o in objs)
        swot_lines = []
        for o in objs:
            for it in _objective_swot_items(o):
                swot_lines.append(f"{it.category.upper()}: {it.text}")
        swot_cell = "\n".join(dict.fromkeys(swot_lines)) if swot_lines else "—"

        ws4.cell(row=r, column=1, value=k.code)
        ws4.cell(row=r, column=2, value=k.name)
        ws4.cell(row=r, column=3, value="مشترک شرکت")
        ws4.cell(row=r, column=4, value=k.target_1405 or "—")
        ws4.cell(row=r, column=5, value=k.actual_1405 or "—")
        ws4.cell(row=r, column=6, value=(f"{pct}%" if pct is not None else "—"))
        ws4.cell(row=r, column=7, value=obj_cell)
        ws4.cell(row=r, column=8, value=swot_cell)
        if color:
            ws4.cell(row=r, column=6).fill = PCT_FILL[color]
        for c in range(1, 9):
            cell = ws4.cell(row=r, column=c)
            cell.alignment = WRAP
            cell.border = BORDER
        r += 1

    for entry in operational_map.values():
        k = entry["kpi"]
        objs = entry["objectives"]
        pct = k.manual_progress_value
        color = _kpi_pct_color(pct)
        obj_cell = "\n".join(f"{o.code} — {o.title}" for o in objs)
        swot_lines = []
        for o in objs:
            for it in _objective_swot_items(o):
                swot_lines.append(f"{it.category.upper()}: {it.text}")
        swot_cell = "\n".join(dict.fromkeys(swot_lines)) if swot_lines else "—"

        ws4.cell(row=r, column=1, value=k.code)
        ws4.cell(row=r, column=2, value=k.title)
        ws4.cell(row=r, column=3, value="عملیاتی")
        ws4.cell(row=r, column=4, value=k.target_1405 or "—")
        ws4.cell(row=r, column=5, value=k.actual_1405 or "—")
        ws4.cell(row=r, column=6, value=(f"{pct}%" if pct is not None else "—"))
        ws4.cell(row=r, column=7, value=obj_cell)
        ws4.cell(row=r, column=8, value=swot_cell)
        if color:
            ws4.cell(row=r, column=6).fill = PCT_FILL[color]
        for c in range(1, 9):
            cell = ws4.cell(row=r, column=c)
            cell.alignment = WRAP
            cell.border = BORDER
        r += 1

    for k, o in custom_list:
        pct = k.progress_pct
        color = _kpi_pct_color(pct)
        swot_cell = "\n".join(f"{it.category.upper()}: {it.text}" for it in _objective_swot_items(o)) or "—"

        ws4.cell(row=r, column=1, value="—")
        ws4.cell(row=r, column=2, value=k.name)
        ws4.cell(row=r, column=3, value="اختصاصی هدف")
        ws4.cell(row=r, column=4, value=k.target or "—")
        ws4.cell(row=r, column=5, value=k.actual or "—")
        ws4.cell(row=r, column=6, value=(f"{pct}%" if pct is not None else "—"))
        ws4.cell(row=r, column=7, value=f"{o.code} — {o.title}")
        ws4.cell(row=r, column=8, value=swot_cell)
        if color:
            ws4.cell(row=r, column=6).fill = PCT_FILL[color]
        for c in range(1, 9):
            cell = ws4.cell(row=r, column=c)
            cell.alignment = WRAP
            cell.border = BORDER
        r += 1

    widths4 = [8, 28, 14, 12, 12, 10, 30, 30]
    for i, w in enumerate(widths4, start=1):
        ws4.column_dimensions[get_column_letter(i)].width = w
    for rr in range(2, r):
        ws4.row_dimensions[rr].height = 46

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT StratMap Excel (4 sheets)", f"{current_bu.name} — {len(objectives)} هدف")
    response = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    safe_name = current_bu.name.replace(" ", "-")
    response["Content-Disposition"] = f'attachment; filename="nagshe-esteratejik-{safe_name}.xlsx"'
    return response


# ============================== مدیریت کاربران ==============================

def _superuser_required(request):
    if not request.user.is_authenticated or not request.user.is_superuser:
        return False
    return True


@login_required
def user_list(request):
    if not _superuser_required(request):
        messages.error(request, "دسترسی به این بخش فقط برای مدیر سامانه مجاز است.")
        return redirect("strategic:home")

    from django.contrib.auth.models import User
    from strategic.permission_sections import SECTIONS

    users = User.objects.all().select_related("profile").order_by("-date_joined")
    for u in users:
        if u.is_superuser:
            u.granted_sections = ["ادمین کامل"]
        else:
            perm_codenames = set(u.user_permissions.values_list("codename", flat=True))
            u.granted_sections = [
                label for key, (label, models_, _) in SECTIONS.items()
                if f"change_{models_[0].lower()}" in perm_codenames
            ]
            u.view_only_sections = [
                label for key, (label, models_, _) in SECTIONS.items()
                if f"view_{models_[0].lower()}" in perm_codenames
                and f"change_{models_[0].lower()}" not in perm_codenames
            ]
    return render(request, "strategic/user_list.html", {
        "active_page": "user_list", "users": users,
    })


@login_required
def user_edit(request, pk=None):
    if not _superuser_required(request):
        messages.error(request, "دسترسی به این بخش فقط برای مدیر سامانه مجاز است.")
        return redirect("strategic:home")

    from django.contrib.auth.models import User, Permission
    from strategic.models import UserProfile, BusinessUnit
    from strategic.permission_sections import SECTIONS, permissions_for_section, view_codename, permission_key_for_page

    instance = get_object_or_404(User, pk=pk) if pk else None

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        first_name = request.POST.get("first_name", "").strip()
        last_name = request.POST.get("last_name", "").strip()
        email = request.POST.get("email", "").strip()
        is_admin = request.POST.get("is_admin") == "on"
        bu_id = request.POST.get("business_unit") or None
        phone = request.POST.get("phone", "").strip()
        new_password = request.POST.get("new_password", "").strip()
        is_active = request.POST.get("is_active") == "on"
        selected_sections = request.POST.getlist("sections")
        selected_view_sections = request.POST.getlist("view_sections")

        if not username:
            messages.error(request, "نام کاربری الزامی است.")
            return redirect("strategic:user_edit", pk=pk) if pk else redirect("strategic:user_add")

        if instance:
            user_obj = instance
            if User.objects.exclude(pk=user_obj.pk).filter(username=username).exists():
                messages.error(request, "این نام کاربری قبلاً استفاده شده است.")
                return redirect("strategic:user_edit", pk=pk)
            user_obj.username = username
        else:
            if User.objects.filter(username=username).exists():
                messages.error(request, "این نام کاربری قبلاً استفاده شده است.")
                return redirect("strategic:user_add")
            if not new_password:
                messages.error(request, "برای کاربر جدید، تعیین رمز عبور الزامی است.")
                return redirect("strategic:user_add")
            user_obj = User(username=username)

        user_obj.first_name = first_name
        user_obj.last_name = last_name
        user_obj.email = email
        user_obj.is_active = is_active
        user_obj.is_staff = True  # برای دسترسی به بخش‌های مدیریتی سامانه لازم است
        user_obj.is_superuser = is_admin
        if new_password:
            user_obj.set_password(new_password)
        user_obj.save()

        # اعمال دقیق مجوزها: فقط مجوزهای مربوط به بخش‌های تیک‌خورده
        if is_admin:
            user_obj.user_permissions.clear()
        else:
            all_codenames = []
            for key in SECTIONS:
                all_codenames.extend(permissions_for_section(key))
                all_codenames.append(view_codename(key))
            all_codenames.append("finalize_scorecard")
            all_perm_ids = list(Permission.objects.filter(
                content_type__app_label="strategic", codename__in=all_codenames
            ).values_list("pk", flat=True))
            user_obj.user_permissions.remove(*all_perm_ids)

            selected_codenames = []
            for key in selected_sections:
                if key in SECTIONS:
                    selected_codenames.extend(permissions_for_section(key))
                    selected_codenames.append(view_codename(key))  # ویرایش، مشاهده را هم شامل می‌شود
            for key in selected_view_sections:
                if key in SECTIONS:
                    selected_codenames.append(view_codename(key))
            if request.POST.get("finalize_scorecard") == "on":
                selected_codenames.append("finalize_scorecard")
            selected_perms = Permission.objects.filter(
                content_type__app_label="strategic", codename__in=selected_codenames
            )
            user_obj.user_permissions.add(*selected_perms)

        profile, _ = UserProfile.objects.get_or_create(user=user_obj)
        profile.phone = phone
        profile.business_unit_id = bu_id
        profile.save()

        action = "UPDATE User" if instance else "CREATE User"
        _log_action(request, action, f"{user_obj.username} — ویرایش: {', '.join(selected_sections) or ('ادمین کامل' if is_admin else 'هیچ‌کدام')} — مشاهده: {', '.join(selected_view_sections) or '—'}")
        messages.success(request, f"کاربر «{username}» با موفقیت ذخیره شد.")
        return redirect("strategic:user_list")

    profile = getattr(instance, "profile", None) if instance else None
    current_perm_codenames = set(instance.user_permissions.values_list("codename", flat=True)) if instance else set()
    sections_ui = []
    for key, (label, model_names, bu_scoped) in SECTIONS.items():
        change_codename = f"change_{model_names[0].lower()}"
        view_cn = f"view_{model_names[0].lower()}"
        from strategic.permission_sections import VISIBILITY_SECTIONS, VISIBILITY_TO_PERMISSION_KEY
        has_page = key in VISIBILITY_SECTIONS or key in VISIBILITY_TO_PERMISSION_KEY.values()
        sections_ui.append({
            "key": key, "label": label, "bu_scoped": bu_scoped,
            "checked": change_codename in current_perm_codenames,
            "has_view": has_page, "view_only": key == "executive_show",
            "extra_finalize": key == "scorecard", "finalize_checked": "finalize_scorecard" in current_perm_codenames,
            "view_checked": view_cn in current_perm_codenames or change_codename in current_perm_codenames,
        })

    return render(request, "strategic/user_form.html", {
        "active_page": "user_list", "instance": instance, "profile": profile,
        "business_units": BusinessUnit.objects.all(),
        "sections_ui": sections_ui,
    })


@login_required
def user_toggle_active(request, pk):
    if not _superuser_required(request) or request.method != "POST":
        messages.error(request, "این عملیات مجاز نیست.")
        return redirect("strategic:user_list")

    from django.contrib.auth.models import User
    user_obj = get_object_or_404(User, pk=pk)
    if user_obj.pk == request.user.pk:
        messages.error(request, "نمی‌توانید حساب کاربری خودتان را غیرفعال کنید.")
        return redirect("strategic:user_list")

    user_obj.is_active = not user_obj.is_active
    user_obj.save(update_fields=["is_active"])
    _log_action(request, "TOGGLE User active", f"{user_obj.username} -> {user_obj.is_active}")
    messages.success(request, f"وضعیت کاربر «{user_obj.username}» تغییر کرد.")
    return redirect("strategic:user_list")


@login_required
def section_visibility(request):
    """پنل مدیریتی: کدام بخش‌های سامانه برای کاربر مهمان (بدون ورود) قابل مشاهده
    باشند. فقط مدیر کل (superuser) به این صفحه دسترسی دارد."""
    if not _superuser_required(request):
        messages.error(request, "دسترسی به این بخش فقط برای مدیر سامانه مجاز است.")
        return redirect("strategic:home")

    from strategic.models import SectionVisibility
    from strategic.permission_sections import VISIBILITY_SECTIONS

    if request.method == "POST":
        public_keys = set(request.POST.getlist("public_keys"))
        for key, label in VISIBILITY_SECTIONS.items():
            obj, _created = SectionVisibility.objects.get_or_create(key=key, defaults={"label": label})
            obj.label = label
            obj.is_public = key in public_keys
            obj.save()
        locked = [label for key, label in VISIBILITY_SECTIONS.items() if key not in public_keys]
        _log_action(request, "UPDATE SectionVisibility", f"بخش‌های قفل‌شده برای مهمان: {', '.join(locked) or 'هیچ‌کدام'}")
        messages.success(request, "تنظیمات دسترسی عمومی بخش‌ها ذخیره شد.")
        return redirect("strategic:section_visibility")

    existing = {row.key: row.is_public for row in SectionVisibility.objects.all()}
    rows = [
        {"key": key, "label": label, "is_public": existing.get(key, True)}
        for key, label in VISIBILITY_SECTIONS.items()
    ]
    return render(request, "strategic/section_visibility.html", {
        "active_page": "section_visibility", "rows": rows,
    })


# ---------------- نتایج ممیزی‌ها ----------------

@guest_gate('audit_findings')
def audit_findings(request):
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_auditfinding" if obj_id else "strategic.add_auditfinding"
        if _has_perm(request, perm):
            instance = get_object_or_404(AuditFinding, pk=obj_id) if obj_id else None
            form = AuditFindingForm(request.POST, instance=instance)
            if form.is_valid():
                form.save()
                _log_action(request, "UPDATE AuditFinding" if obj_id else "CREATE AuditFinding", str(form.instance))
                return redirect("strategic:audit_findings")
        else:
            form = AuditFindingForm()
    else:
        form = AuditFindingForm()

    items = AuditFinding.objects.all()
    q = request.GET.get("q", "").strip()
    ftype = request.GET.get("type", "").strip()
    if q:
        items = items.filter(
            Q(description__icontains=q) | Q(standard__icontains=q) | Q(owner__icontains=q) | Q(corrective_action__icontains=q)
        )
    if ftype:
        items = items.filter(finding_type=ftype)

    all_items = list(AuditFinding.objects.all())
    total = len(all_items)
    strength_n = sum(1 for i in all_items if i.finding_type == "strength")
    nonconf_n = sum(1 for i in all_items if i.finding_type == "nonconformity")
    improve_n = sum(1 for i in all_items if i.finding_type == "improvement")
    with_action_n = sum(1 for i in all_items if i.corrective_action)
    standards_n = len({i.standard for i in all_items if i.standard})

    def pct(part, whole):
        return round(part / whole * 100) if whole else 0

    summary = {
        "total": total,
        "strength": strength_n, "strength_pct": pct(strength_n, total),
        "nonconformity": nonconf_n, "nonconformity_pct": pct(nonconf_n, total),
        "improvement": improve_n, "improvement_pct": pct(improve_n, total),
        "with_action": with_action_n, "with_action_pct": pct(with_action_n, total),
        "standards": standards_n,
    }

    return render(request, "strategic/audit_findings.html", {
        "active_page": "audit_findings", "items": items, "form": form, "q": q, "ftype": ftype,
        "total_count": total, "summary": summary,
    })


def audit_finding_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_auditfinding"):
        obj = get_object_or_404(AuditFinding, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE AuditFinding", label)
    return redirect("strategic:audit_findings")


_AUDIT_FINDING_EXCEL_HEADERS = [
    "شناسه (دست‌نزنید)", "شرح", "نوع (نقاط قوت/عدم انطباق/توصیه بهبود)", "استاندارد مرتبط", "مالک",
    "مجری فرآیند", "سال", "دوره ممیزی (ماه شمسی)", "اقدام اصلاحی",
]


def audit_findings_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:audit_findings")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "نتایج ممیزی‌ها"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_AUDIT_FINDING_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    type_fa = dict(AuditFinding.TYPE_CHOICES)
    period_fa = dict(AuditFinding.MONTH_CHOICES)
    for row_i, a in enumerate(AuditFinding.objects.all(), start=2):
        values = [
            a.pk, a.description, type_fa.get(a.finding_type, a.finding_type), a.standard, a.owner,
            a.executor, a.year, period_fa.get(a.audit_period, a.audit_period), a.corrective_action,
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [12, 42, 16, 26, 20, 20, 10, 14, 34]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w
    ws.freeze_panes = "A2"

    from openpyxl.worksheet.datavalidation import DataValidation

    type_list = ",".join(v for _, v in AuditFinding.TYPE_CHOICES)
    dv_type = DataValidation(type="list", formula1=f'"{type_list}"', allow_blank=True, showDropDown=False)
    dv_type.error = "لطفاً فقط یکی از سه گزینه‌ی موجود در فهرست را انتخاب کنید."
    dv_type.errorTitle = "مقدار نامعتبر"
    ws.add_data_validation(dv_type)
    dv_type.add("C2:C1000")

    period_list = ",".join(v for _, v in AuditFinding.MONTH_CHOICES)
    dv_period = DataValidation(type="list", formula1=f'"{period_list}"', allow_blank=True, showDropDown=False)
    dv_period.error = "لطفاً فقط یکی از ماه‌های شمسی فهرست را انتخاب کنید."
    dv_period.errorTitle = "مقدار نامعتبر"
    ws.add_data_validation(dv_period)
    dv_period.add("H2:H1000")

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT AuditFinding Excel", f"{AuditFinding.objects.count()} ردیف")
    response = HttpResponse(
        buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="natayej-momayezi-ha.xlsx"'
    return response


def audit_findings_import(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:audit_findings")
    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:audit_findings")

    import openpyxl
    try:
        wb = openpyxl.load_workbook(request.FILES["excel_file"], data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:audit_findings")

    type_by_fa = {v: k for k, v in AuditFinding.TYPE_CHOICES}
    period_by_fa = {v: k for k, v in AuditFinding.MONTH_CHOICES}

    def _s(v):
        return "" if v is None else str(v).strip()

    def _i(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    created, updated, skipped = 0, 0, 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not (row[1] if len(row) > 1 else None):
            skipped += 1
            continue
        record_id = _i(row[0]) if len(row) > 0 else None
        defaults = dict(
            description=_s(row[1]),
            finding_type=type_by_fa.get(_s(row[2]), "nonconformity") if len(row) > 2 else "nonconformity",
            standard=_s(row[3]) if len(row) > 3 else "",
            owner=_s(row[4]) if len(row) > 4 else "",
            executor=_s(row[5]) if len(row) > 5 else "",
            year=_s(row[6]) if len(row) > 6 else "",
            audit_period=period_by_fa.get(_s(row[7]), "") if len(row) > 7 else "",
            corrective_action=_s(row[8]) if len(row) > 8 else "",
        )
        # شناسه‌ی صریح (ستون اول) — پر بود = به‌روزرسانی دقیق، خالی بود = رکورد جدید
        existing = AuditFinding.objects.filter(pk=record_id).first() if record_id else None
        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            updated += 1
        else:
            AuditFinding.objects.create(**defaults)
            created += 1

    _log_action(request, "IMPORT AuditFinding Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(request, f"وارد کردن انجام شد: {created} نتیجه‌ی جدید، {updated} به‌روزرسانی‌شده. {skipped} ردیف نامعتبر رد شد.")
    return redirect("strategic:audit_findings")


# =====================================================================================
# نمای اجرایی/هیات مدیره — «داستان هر کسب‌وکار در یک نگاه» — فقط با آدرس مستقیم /show/
# عمداً به هیچ منویی وصل نیست. این بلوک کاملاً مستقل است (توابع زیر + دو فایل قالب
# اختصاصی + یک خط مسیر در urls.py) و برای حذف کامل کافی‌ست همین توابع (تا انتهای
# فایل)، همان یک خط از urls.py، و دو فایل templates/strategic/executive_show.html و
# templates/strategic/_executive_obj_row.html حذف شوند — بدون اثر روی جای دیگر.
# نمودار روند شاخص‌ها در این نما از همان endpoint و کتابخانه‌ی Chart.js موجودِ
# «بانک شاخص‌های عملیاتی» (operational_kpi_trend_data) استفاده می‌کند و چیز جدیدی
# اضافه نمی‌کند.
# =====================================================================================

RISK_ZONE_COLOR = {"crit": "#8a1f1f", "high": "#b03b34", "med": "#c17f1e", "low": "#6b7a8a"}
RISK_ZONE_LABEL = {"crit": "بحرانی", "high": "بالا", "med": "متوسط", "low": "پایین"}


def _sparkline_points(values, width=58, height=20, pad=2):
    """رشته‌ی points برای یک نمودار خطی خیلی کوچک (sparkline) داخل SVG می‌سازد؛
    اگر کمتر از دو نقطه‌ی داده وجود داشته باشد چیزی برنمی‌گرداند (به‌جای حدس زدن)."""
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return None
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1
    n = len(vals)
    step = (width - 2 * pad) / (n - 1)
    pts = []
    for idx, v in enumerate(vals):
        x = pad + idx * step
        y = pad + (height - 2 * pad) * (1 - (v - lo) / rng)
        pts.append(f"{x:.1f},{y:.1f}")
    return " ".join(pts)


def _executive_bu_story(bu, objectives_all, initiatives_all, risks_all):
    """داده‌ی کارت داستانِ یک کسب‌وکار را از روی مدل‌های موجود می‌سازد — بدون هیچ فیلد
    جدیدی در دیتابیس؛ صرفاً تجمیع و روایت‌سازی از داده‌ای که همین حالا در سامانه هست."""
    bu_objectives = [o for o in objectives_all if o.business_unit_id == bu.pk]
    bu_initiatives = [i for i in initiatives_all if i.business_unit_id == bu.pk]
    bu_risks = [r for r in risks_all if r.linked_objective and r.linked_objective.business_unit_id == bu.pk]

    # پیوند استراتژیک: محورهای استراتژیک همان کسب‌وکار (یا در نبود محور، منظرهای BSC هدف‌ها)
    themes = list(bu.themes.all().order_by("order"))
    tags = [t.name for t in themes]
    if not tags:
        seen_p = []
        for o in bu_objectives:
            label = o.get_perspective_display()
            if label not in seen_p:
                seen_p.append(label)
        tags = seen_p

    # عملکرد: تا ۴ هدف دارای شاخص محاسبه‌شده، اولویت با پرمایه‌ترین/بحرانی‌ترین‌ها
    # (خلاصه‌ی سریع بالای بخش عملکرد — نسخه‌ی کامل همه‌ی اهداف در «objectives_full» است)
    perf_candidates = [o for o in bu_objectives if o.computed_pct is not None]
    perf_candidates.sort(key=lambda o: (0 if o.computed_status == "risk" else 1, -(o.computed_pct or 0)))
    ARROW = {"on": "▲", "watch": "►", "risk": "▼"}
    performance = []
    for o in perf_candidates[:4]:
        performance.append({
            "label": o.kpi or o.title,
            "pct": o.computed_pct,
            "color": o.computed_status_color,
            "status_label": o.computed_status_label,
            "arrow": ARROW.get(o.computed_status, "►"),
        })

    # نقشه‌ی هدف← پروژه‌هایی که به آن وصل‌اند (طبق خواسته‌ی صریح مدیریت: پروژه‌ها
    # جدا نایستند، زیر همان استراتژی/هدفی که به آن خدمت می‌کنند نمایش داده شوند)
    obj_to_initiatives = {}
    for i in bu_initiatives:
        for o in i.objectives.all():
            obj_to_initiatives.setdefault(o.pk, []).append(i)
    linked_initiative_ids = {i.pk for lst in obj_to_initiatives.values() for i in lst}
    unlinked_count = sum(1 for i in bu_initiatives if i.pk not in linked_initiative_ids)
    proj_status_rank = {"done": 0, "in_progress": 1, "deviation": 2}

    # نقشه‌ی هدف← ریسک‌هایی که آن را تهدید می‌کنند (پیشنهاد تاییدشده: زیر همان
    # استراتژی، کنار پروژه‌های سبز، با رنگ قرمز/نارنجی نشان داده شوند)
    obj_to_risks = {}
    for r in bu_risks:
        obj_to_risks.setdefault(r.linked_objective_id, []).append(r)

    # اهداف استراتژیک و شاخص‌ها — فهرست کامل (نه فقط خلاصه)، هر هدف با شاخص‌های
    # کلان/عملیاتی وصل‌شده به آن، مقدار واقعی هرکدام (هدف/عملکرد ۱۴۰۵) و روند چندماهه‌ی
    # آن (در صورت ثبت)، هدف کلان هلدینگی که این استراتژی به آن خدمت می‌کند، پروژه‌هایی
    # که آن را اجرا می‌کنند، و ریسک‌هایی که تهدیدش می‌کنند
    PERSP_ORDER = {"financial": 0, "customer": 1, "process": 2, "learning": 3}
    # همون رنگ‌هایی که خودِ نقشه‌ی استراتژیک (stratmap.html) برای هر منظر استفاده می‌کنه
    # (--fin/--cust/--proc/--learn) تا این نما با نقشه‌ی استراتژیک یکدست باشه.
    PERSP_COLOR = {
        "financial": "#0f8a6a",
        "customer": "#1183c9",
        "process": "#7b5cd6",
        "learning": "#d08a1f",
    }
    objectives_full = []
    for o in sorted(bu_objectives, key=lambda o: (PERSP_ORDER.get(o.perspective, 9), o.order, o.code)):
        kpi_rows = []
        company_goal = None
        for k in o.linked_kpis.all():
            kpi_rows.append({
                "code": k.code, "name": k.name, "unit": k.unit,
                "target": k.target_1405, "actual": k.actual_1405,
                "value": k.manual_progress_value,
                "is_company": True,
                "sparkline": None,
                "trend_id": None,
                "kpi_pk": None,
            })
            if company_goal is None:
                co = k.objectives.first()
                if co:
                    company_goal = co.title
        for k in o.linked_operational_kpis.all():
            tps = sorted(k.trend_points.all(), key=lambda tp: (tp.year, tp.month))
            has_trend = len(tps) >= 2
            kpi_rows.append({
                "code": k.code, "name": k.title, "unit": k.unit,
                "target": k.target_1405, "actual": k.actual_1405,
                "value": k.manual_progress_value,
                "is_company": False,
                "sparkline": _sparkline_points([tp.actual_value for tp in tps]),
                # کلیک روی این شاخص، همان نمودار روند (Chart.js) بانک شاخص‌های عملیاتی
                # را از طریق همان endpoint موجود (operational_kpi_trend_data) باز می‌کند
                "trend_id": f"kpi-{k.pk}" if has_trend else None,
                "kpi_pk": k.pk if has_trend else None,
            })

        obj_projects = sorted(
            obj_to_initiatives.get(o.pk, []),
            key=lambda i: (proj_status_rank.get(i.status, 3), -i.progress),
        )

        obj_risks = sorted(obj_to_risks.get(o.pk, []), key=lambda r: -r.residual_score)
        risk_rows = [{
            "title": r.title,
            "zone": r.zone,
            "zone_color": RISK_ZONE_COLOR.get(r.zone, "#6b7a8a"),
            "zone_label": RISK_ZONE_LABEL.get(r.zone, r.zone),
            "score": r.residual_score,
            "category_label": r.get_category_display(),
            "response_label": r.get_response_strategy_display(),
            "trend": r.trend,
        } for r in obj_risks[:3]]

        objectives_full.append({
            "id": o.pk,
            "code": o.code,
            "title": o.title,
            "perspective": o.get_perspective_display(),
            "persp_color": PERSP_COLOR.get(o.perspective, "#6b7a8a"),
            "kpi_text": o.kpi,
            "pct": o.computed_pct,
            "color": o.computed_status_color,
            "status_label": o.computed_status_label,
            "arrow": ARROW.get(o.computed_status, "►"),
            "kpis": kpi_rows,
            "company_goal": company_goal,
            "projects": obj_projects,
            "risks": risk_rows,
            "_status": o.computed_status,
        })

    # نمای «یک‌نگاه» برای هیات مدیره: فقط ۵ هدف مهم‌ترین/بحرانی‌ترین به‌صورت باز نمایش
    # داده می‌شود (مدیریت بر مبنای استثنا)؛ بقیه در یک آکاردئون قابل‌بازشدن قرار می‌گیرند
    # تا کارت شلوغ نشود ولی هیچ هدفی هم از سامانه پنهان نماند.
    def _obj_priority(o):
        has_score = 0 if o["pct"] is not None else 1
        status_rank = {"risk": 0, "watch": 1, "on": 2}.get(o["_status"], 3)
        return (has_score, status_rank, -(o["pct"] or 0))

    objectives_top = sorted(objectives_full, key=_obj_priority)[:5]
    top_ids = {o["id"] for o in objectives_top}
    objectives_rest = [o for o in objectives_full if o["id"] not in top_ids]

    # طبق بازخورد مدیریت: پروژه‌ها دیگر لیست جدا ندارند — همان نمونه‌های Initiative
    # که زیر هر هدف در objectives_full نشان داده می‌شوند را با متن هاور ردیابی منشأ
    # غنی می‌کنیم (روی خودِ همان آبجکت‌ها، پس در هر جا استفاده شوند این مقدار هست).
    for i in bu_initiatives:
        i.provenance_hover = i.traced_origins_hover_text

    # منشأ: ردیابی خودکار منابع پایه‌ی پروژه‌های این کسب‌وکار (PESTEL/پورتر/ذی‌نفع/...)
    origin_types = []
    for i in bu_initiatives:
        for o in i.traced_origins:
            t = o.get("source_type")
            if t and t not in origin_types:
                origin_types.append(t)
    if origin_types:
        origin_text = "این کسب‌وکار بر پایه " + "، ".join(origin_types[:4]) + " در تحلیل‌های راهبردی سامانه ریشه دارد."
    elif themes:
        origin_text = "مسیر این کسب‌وکار حول محورهای " + "، ".join(tags[:3]) + " در نقشه استراتژیک تعریف شده است."
    else:
        origin_text = "برای این کسب‌وکار هنوز هدف یا پروژه‌ای در سامانه ثبت نشده است."

    # جمع‌بندی/تاثیر: یک جمله‌ی نهایی بر اساس آمار واقعی
    on_track = sum(1 for o in bu_objectives if o.computed_status == "on")
    total_scored = len(perf_candidates)
    done_count = sum(1 for i in bu_initiatives if i.status == "done")
    active_count = sum(1 for i in bu_initiatives if i.status == "in_progress")
    if total_scored:
        impact_text = f"{on_track} از {total_scored} هدف استراتژیک دارای شاخص، در مسیر برنامه است"
        if active_count or done_count:
            impact_text += f" و از {len(bu_initiatives)} پروژه این کسب‌وکار، {done_count} مورد به نتیجه رسیده و {active_count} مورد در حال اجراست."
        else:
            impact_text += "."
    elif bu_initiatives:
        impact_text = f"از {len(bu_initiatives)} پروژه این کسب‌وکار، {done_count} مورد به نتیجه رسیده و {active_count} مورد در حال اجراست."
    else:
        impact_text = "این کسب‌وکار هنوز داده‌ی کافی برای جمع‌بندی عملکرد ندارد."

    # امتیاز کلی برای کارت پرتفوی بالای صفحه (+ زاویه‌ی حلقه‌ی شعاعی برای نمایش گرافیکی آن)
    if total_scored:
        overall_pct = round(sum(o.computed_pct for o in perf_candidates) / total_scored)
        overall_color = _pct_color_hex(overall_pct)
    else:
        overall_pct, overall_color = None, "#9aa1ab"
    overall_deg = round((overall_pct or 0) * 3.6)

    # برچسب وضعیت کلی کسب‌وکار (برای شِمای رنگی سریع در نمای پرتفوی)
    if overall_pct is None:
        overall_status_label = "بدون شاخص"
    elif overall_pct >= 90:
        overall_status_label = "در مسیر هدف"
    elif overall_pct >= 80:
        overall_status_label = "نیازمند پیگیری"
    else:
        overall_status_label = "در معرض ریسک"

    return {
        "bu": bu,
        "archetype_label": bu.get_archetype_display(),
        "tags": tags[:5],
        "origin_text": origin_text,
        "performance": performance,
        "objectives_top": objectives_top,
        "objectives_rest": objectives_rest,
        "objectives_rest_count": len(objectives_rest),
        "unlinked_count": unlinked_count,
        "impact_text": impact_text,
        "overall_pct": overall_pct,
        "overall_color": overall_color,
        "overall_deg": overall_deg,
        "overall_status_label": overall_status_label,
        "objective_count": len(bu_objectives),
        "initiative_count": len(bu_initiatives),
        "done_count": done_count,
        "active_count": active_count,
        "on_track": on_track,
    }


def _exec_num(x):
    try:
        return float(str(x).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _exec_fix(s):
    # «ه‌ی» پایانی → «ه» (طبق قاعده‌ی املایی سامانه)
    return re.sub(r"ه\u200cی(?=[\s،؛:.\)\(«»\-—/'\"]|$)", "ه", s or "")


def _executive_dashboard_data():
    """داده‌ی «دیدبان استراتژی» (/show/): درخت OKR سازمان ← معاونت ← مدیریت
    با تحقق هر نتیجه‌ی کلیدی از شاخص متصل، روند ماهانه‌ی ۱۴۰۵ و وضعیت پروژه‌ها.
    فقط می‌خواند؛ چیزی در دیتابیس نمی‌نویسد."""
    import collections
    import datetime

    trend = collections.defaultdict(dict)
    for t in OperationalKPITrendPoint.objects.filter(year="1405"):
        trend[t.kpi_id][int(t.month)] = (_exec_num(t.target), _exec_num(t.actual))

    def kpi_projects(k):
        """پروژه‌های مرتبط با شاخص (مستقیم + از طریق شاخص کلان ارتقایافته)؛ m = ماه شروع در ۱۴۰۵ (۰ = نامشخص/سال دیگر)."""
        out = []
        for ini, _via in _kpi_all_initiatives(k):
            m = 0
            sd = ed = ""
            if ini.start_date:
                js = jdatetime.date.fromgregorian(date=ini.start_date)
                sd = js.strftime("%Y/%m/%d")
                if str(js.year) == "1405":
                    m = js.month  # فقط برای پرچم روی نمودار (شروع در ۱۴۰۵)
            if ini.end_date:
                ed = jdatetime.date.fromgregorian(date=ini.end_date).strftime("%Y/%m/%d")
            out.append(dict(c=ini.code or "", t=_exec_fix(ini.title), s=ini.get_status_display(),
                            d=(ini.status == "done"), pr=ini.progress, m=m, sd=sd, ed=ed))
        return out

    def op_kpi(k):
        if not k:
            return None
        return dict(
            c=k.code, n=_exec_fix(k.title), u=k.unit,
            t=_exec_num(k.target_1405), a=_exec_num(k.actual_1405),
            p=_exec_num(k.progress_1405), m=_exec_num(k.progress_month),
            tr=[trend[k.id].get(i) for i in range(1, 13)] if k.id in trend else None,
            pj=kpi_projects(k),
        )

    def co_kpi(ck):
        pc = _exec_num(ck.progress_1405)
        return dict(
            c=ck.code, n=_exec_fix(ck.name), u=ck.unit,
            t=_exec_num(ck.target_1405), a=_exec_num(ck.actual_1405),
            p=None if pc is None else pc * 100, m=None, tr=None,
        )

    def indicator(l):
        """یک شاخص KR با هدف/عملکرد/درصد خودش، وزن و جهت (کمتر بهتر)."""
        if l.operational_kpi:
            d = op_kpi(l.operational_kpi)
            d["kt"] = "ع"
        else:
            d = co_kpi(l.company_kpi)
            d["kt"] = "ش"
        d["t"], d["a"], d["p"] = l.target, l.actual, l.pct
        d["w"], d["dn"] = l.weight, bool(l.lower_is_better)
        return d

    def key_results(obj):
        res = []
        for k in obj.key_results.prefetch_related("kpi_links__operational_kpi", "kpi_links__company_kpi").order_by("order", "code"):
            # p = درصد KR دقیقاً همان منطق صفحه‌ی OKR (میانگین وزنی شاخص‌ها)؛ ks = شاخص‌های KR
            res.append(dict(c=k.code, t=_exec_fix(k.display_title), w=k.weight, p=k.pct,
                            ks=[indicator(l) for l in k.links if l.kpi]))
        return res

    def objectives(qs):
        return [
            dict(c=o.code, t=_exec_fix(o.title), w=o.scorecard_weight, k=key_results(o))
            for o in qs.order_by("order", "code")
        ]

    units = []
    for u in OrgUnit.objects.order_by("kind", "order"):
        groups = []
        for m in u.managements.order_by("order"):
            ob = objectives(OKRObjective.objects.filter(org_unit=u, level="management", management_ref=m))
            if ob:
                groups.append(dict(n=_exec_fix(m.name), w=m.scorecard_weight, o=ob))
        units.append(dict(n=u.name, g=groups, ind=(u.kind == "ceo_direct")))

    company = objectives(OKRObjective.objects.filter(level="company"))

    today = datetime.date.today()
    divs = collections.defaultdict(lambda: dict(done=0, run=0, late=0))
    for i in Initiative.objects.all():
        d = divs[i.division or i.owner or "—"]
        if i.status == "done":
            d["done"] += 1
        elif i.end_date and i.end_date < today:
            d["late"] += 1
        else:
            d["run"] += 1

    return {"units": units, "co": company, "init": dict(divs)}


@guest_gate('executive_show')
def executive_show(request):
    """دیدبان استراتژی: داشبورد یک‌صفحه‌ای سه‌سطحی (سازمان ← معاونت ← مدیریت)
    بر پایه‌ی OKR با دریل‌دان/دریل‌آپ. داده درون صفحه جاسازی می‌شود و صفحه خودش
    هر چند دقیقه یک‌بار بارگذاری مجدد می‌شود. (جایگزین نمای قدیمی روایی هر کسب‌وکار.)"""
    return render(request, "strategic/executive_show.html", {"dash": _executive_dashboard_data()})


@guest_gate('kpi_heatmap')
def kpi_heatmap(request):
    """نقشه‌ی حرارتی (Treemap) همه‌ی شاخص‌های سیستم — کلان و عملیاتی، در یک نگاه.

    دسته‌بندی بر اساس «دپارتمان مالکِ شاخص» انجام می‌شود، نه بر اساس کسب‌وکار —
    چون کسب‌وکار اصلاً فیلد مستقیمی روی خودِ شاخص نیست (فقط از طریق اتصال به یک
    هدف استراتژیک به‌دست می‌آید)، خیلی از دپارتمان‌ها بین چند کسب‌وکار مشترک‌اند،
    و بیش از نیمی از شاخص‌های عملیاتی اصلاً به هیچ هدفی وصل نیستند. دپارتمان اما
    یک فیلد واقعی و کامل روی خودِ هر شاخص عملیاتی است. شاخص‌های کلان شرکت (که
    اصلاً فیلد دپارتمان ندارند، چون سطح هلدینگ‌اند) در یک دسته‌ی جداگانه قرار
    می‌گیرند.

    اندازه‌ی هر خانه = تعداد هدف‌های استراتژیکی که آن شاخص به آن‌ها وصل است
    (اهمیت راهبردی شاخص) — شاخص‌های بدون هیچ اتصالی هم با کوچک‌ترین اندازه نشان
    داده می‌شوند، نه حذف؛ چون هنوز داده‌ی عملکرد واقعی دارند.
    رنگ هر خانه = درصد تحقق واقعی شاخص (هدف/عملکرد ۱۴۰۵)، با همان آستانه‌های
    رنگی که در سراسر سامانه استفاده می‌شود (_pct_color_hex)."""
    HOLDING_BUCKET = "شاخص‌های کلان"

    op_link_count = {
        row["kpi_id"]: row["n"]
        for row in ObjectiveOperationalKPIWeight.objects.values("kpi_id").annotate(n=Count("id"))
    }
    co_link_count = {
        row["kpi_id"]: row["n"]
        for row in ObjectiveKPIWeight.objects.values("kpi_id").annotate(n=Count("id"))
    }

    dept_items = {}

    for k in OperationalKPI.objects.all():
        dept = k.department or "سایر / بدون دپارتمان"
        pct = k.manual_progress_value
        dept_items.setdefault(dept, []).append({
            "code": k.code,
            "title": k.title,
            "unit": k.unit,
            "target": k.target_1405,
            "actual": k.actual_1405,
            "pct": pct,
            "color": _pct_color_hex(pct),
            "links": op_link_count.get(k.pk, 0),
            "confidential": k.is_confidential,
            "kind": "عملیاتی",
        })

    for k in CompanyKPI.objects.all():
        pct = k.manual_progress_value
        dept_items.setdefault(HOLDING_BUCKET, []).append({
            "code": k.code,
            "title": k.name,
            "unit": k.unit,
            "target": k.target_1405,
            "actual": k.actual_1405,
            "pct": pct,
            "color": _pct_color_hex(pct),
            "links": co_link_count.get(k.pk, 0),
            "confidential": False,
            "kind": "کلان",
        })

    departments = []
    for name, items in dept_items.items():
        scored = [i["pct"] for i in items if i["pct"] is not None]
        avg_pct = round(sum(scored) / len(scored)) if scored else None
        departments.append({
            "name": name,
            "items": sorted(items, key=lambda i: (-i["links"], i["code"])),
            "count": len(items),
            "avg_pct": avg_pct,
            "avg_color": _pct_color_hex(avg_pct),
            "is_holding": name == HOLDING_BUCKET,
        })
    departments.sort(key=lambda d: (d["is_holding"], -d["count"]))

    total_kpis = OperationalKPI.objects.count() + CompanyKPI.objects.count()
    scored_total = sum(1 for d in departments for i in d["items"] if i["pct"] is not None)

    return render(request, "strategic/kpi_heatmap.html", {
        "active_page": "kpi_heatmap",
        "departments": departments,
        "total_kpis": total_kpis,
        "total_departments": len(departments),
        "scored_total": scored_total,
    })


# ---------------- استراتژی‌های وظیفه‌ای (بر اساس چارت سازمانی) ----------------

_FS_PERSP_COLOR = {
    "financial": "#C9A227", "customer": "#2E6F9E", "process": "#3E7A52", "learning": "#6C56A3",
}


@guest_gate('functional_strategies')
def functional_strategies(request):
    """صفحه استراتژی‌های وظیفه‌ای — چارت سازمانی (مدیرعامل ← مدیریت‌های مستقل / معاونت‌ها ← مدیریت‌ها)
    با جدول فشرده‌ی هر مدیریت که شاخص‌ها و پروژه‌های مرتبط را زنده از نقشه استراتژیک نشان می‌دهد.

    واحدهای سطح بالای چارت (مدیریت‌های مستقل / معاونت‌ها) از مدل OrgUnit خوانده می‌شوند و
    از پنل ادمین (OrgUnit) قابل افزودن/حذف/تغییر ترتیب‌اند — چیزی در کد هاردکد نشده."""

    form = FunctionalStrategyForm()
    if request.method == "POST":
        obj_id = request.POST.get("obj_id")
        perm = "strategic.change_functionalstrategy" if obj_id else "strategic.add_functionalstrategy"
        instance = get_object_or_404(FunctionalStrategy, pk=obj_id) if obj_id else None
        if _has_perm(request, perm):
            form = FunctionalStrategyForm(request.POST, instance=instance)
            if form.is_valid():
                obj = form.save()
                _log_action(request, "UPDATE FunctionalStrategy" if obj_id else "CREATE FunctionalStrategy", str(obj))
                # بعد از ذخیره، کاربر را به همان معاونت/مدیریتی که رویش کار می‌کرد برگردان —
                # نه به اولین گروه چارت (پیش‌فرض صفحه). به همین دلیل شناسه واحد سازمانی و
                # نام مدیریت در querystring پاس داده می‌شود تا جاوااسکریپت صفحه، انتخاب
                # فعلی را بازیابی کند.
                from urllib.parse import urlencode
                qs = urlencode({"unit": obj.org_unit_id, "mgmt": obj.management})
                return redirect(f"{reverse('strategic:functional_strategies')}?{qs}")
            else:
                messages.error(request, "فرم نامعتبر است؛ لطفاً موارد را بررسی کنید.")

    qs = (
        FunctionalStrategy.objects.all()
        .select_related("org_unit")
        .prefetch_related(
            "linked_objectives", "linked_objectives__business_unit",
            "linked_objectives__linked_kpis",
            "linked_operational_kpis__initiatives",
        )
        .order_by("org_unit__kind", "org_unit__order", "management", "order")
    )

    def build_row(fs):
        objs = list(fs.linked_objectives.all())
        kpis = fs.resolved_kpis
        inits = fs.resolved_initiatives
        obj_short = ""
        # تولتیپ باید کد هدف (مثل F2) و کسب‌وکارش را هم نشان دهد، نه فقط عنوان خام
        obj_lines = []
        for o in objs:
            obj_lines.append(f"{o.code} — [{o.business_unit.name if o.business_unit else 'بدون کسب‌وکار'}] {o.title}")
            macro = [f"{k.code} — {k.name}" for k in o.linked_kpis.all()]
            if macro:
                obj_lines.append("   شاخص کلان: " + "؛ ".join(macro))
        obj_tooltip = "\n".join(obj_lines)
        obj_color = _FS_PERSP_COLOR.get(objs[0].perspective, "#94A3B8") if objs else "#94A3B8"
        if objs:
            t = objs[0].title
            obj_short = (t[:46] + "…") if len(t) > 46 else t
            if len(objs) > 1:
                obj_short += f" +{len(objs) - 1}"
        def _kpi_line(k):
            head = f"{k['code']} — {k['label']}" if k["code"] else k["label"]
            target_txt = k["target"] or "—"
            actual_txt = k["actual"] or "—"
            pct_txt = f"{k['pct']}٪" if k["pct"] is not None else "—"
            return f"{head} — هدف: {target_txt} — عملکرد: {actual_txt} — تحقق: {pct_txt}"
        kpi_tooltip = "\n".join(_kpi_line(k) for k in kpis)
        init_tooltip = "\n".join(
            f"{i.title} — {i.get_status_display()} ({i.progress}٪)" for i in inits
        )
        # میانگین تحقق شاخص‌ها: فقط شاخص‌هایی که درصد تحقق دارند (بدون اونایی که هنوز
        # عددی ثبت نشده). میانگین پیشرفت پروژه‌ها: فقط آیتم‌های نوع «پروژه» (نه «اقدام»)،
        # چون فقط برای پروژه‌ها فیلد پیشرفت معنادار پایش می‌شود.
        scored_kpis = [k for k in kpis if k["pct"] is not None]
        kpi_avg_pct = round(sum(k["pct"] for k in scored_kpis) / len(scored_kpis)) if scored_kpis else None
        project_inits = [i for i in inits if i.item_type == "project"]
        init_avg_pct = round(sum(i.progress for i in project_inits) / len(project_inits)) if project_inits else None
        return {
            "id": fs.pk, "title": fs.title, "cls": fs.match_class,
            "hasObj": bool(objs), "objShort": obj_short, "objTooltip": obj_tooltip, "objColor": obj_color,
            "kpiCount": len(kpis), "kpiTooltip": kpi_tooltip, "kpiAvgPct": kpi_avg_pct,
            "initCount": len(inits), "initTooltip": init_tooltip, "initAvgPct": init_avg_pct,
            # برای پرشدن فرم ویرایش:
            "orgUnitId": fs.org_unit_id, "management": fs.management, "order": fs.order,
            "basis": fs.basis,
            "linkedObjIds": [o.pk for o in objs],
            "linkedKpiIds": [k.pk for k in fs.linked_operational_kpis.all()],
        }

    # مدیریت‌ها به تفکیک واحد سازمانی، با ردیف‌های کامل هر مدیریت
    by_unit = {}
    for fs in qs:
        by_unit.setdefault(fs.org_unit_id, {}).setdefault(fs.management, []).append(fs)

    from strategic.models import Management
    for _m in Management.objects.all():
        by_unit.setdefault(_m.org_unit_id, {}).setdefault(_m.name, [])

    def build_group(unit):
        mgmts_raw = by_unit.get(unit.pk, {})
        managements = []
        strong = none = 0
        all_rows = []
        for mgmt_name, items in mgmts_raw.items():
            rows = [build_row(fs) for fs in items]
            all_rows.extend(rows)
            m_strong = sum(1 for r in rows if r["cls"] == "strong")
            m_none = len(rows) - m_strong
            strong += m_strong
            none += m_none
            managements.append({
                "name": mgmt_name, "strong": m_strong, "none": m_none, "rows": rows,
            })
        managements.sort(key=lambda m: m["name"])
        total = strong + none

        # میانگین تحقق شاخص‌ها/پروژه‌های کل معاونت — میانگین همان مقادیر kpiAvgPct/initAvgPct
        # هر استراتژی وظیفه‌ای این معاونت (نه میانگین مستقیم روی همه‌ی شاخص‌ها؛ یعنی ابتدا
        # هر استراتژی یک عدد می‌شود، بعد میانگین بین استراتژی‌ها گرفته می‌شود).
        scored_kpi_rows = [r["kpiAvgPct"] for r in all_rows if r["kpiAvgPct"] is not None]
        group_kpi_avg = round(sum(scored_kpi_rows) / len(scored_kpi_rows)) if scored_kpi_rows else None
        scored_init_rows = [r["initAvgPct"] for r in all_rows if r["initAvgPct"] is not None]
        group_init_avg = round(sum(scored_init_rows) / len(scored_init_rows)) if scored_init_rows else None

        return {
            "key": unit.pk, "title": unit.name,
            "total": total, "strong": strong, "none": none,
            "strongPct": round(strong / total * 100) if total else 0,
            "nonePct": round(none / total * 100) if total else 0,
            "kpiAvgPct": group_kpi_avg, "initAvgPct": group_init_avg,
            "managements": managements,
        }

    all_units = list(OrgUnit.objects.all().order_by("kind", "order", "name"))
    ceo_direct_units = [u for u in all_units if u.kind == "ceo_direct"]
    deputy_units = [u for u in all_units if u.kind == "deputy"]

    # هر دو ردیف (مدیریت‌های مستقل و معاونت‌ها) از OrgUnit ساخته می‌شوند — از پنل ادمین
    # قابل افزودن/حذف/تغییر ترتیب‌اند، هیچ‌کدام در کد هاردکد نیست.
    ceo_direct_list = [build_group(u) for u in ceo_direct_units]
    deputies = [build_group(u) for u in deputy_units]

    return render(request, "strategic/functional_strategies.html", {
        "active_page": "functional_strategies",
        "ceo_direct_list_json": json.dumps(ceo_direct_list, ensure_ascii=False),
        "deputies_json": json.dumps(deputies, ensure_ascii=False),
        "total_count": qs.count(),
        "total_managements": FunctionalStrategy.objects.values("management").distinct().count(),
        "form": form,
        "all_org_units": all_units,
        "org_unit_kind_choices": OrgUnit.KIND_CHOICES,
    })


def functional_strategy_delete(request, pk):
    if request.method == "POST" and _has_perm(request, "strategic.delete_functionalstrategy"):
        obj = get_object_or_404(FunctionalStrategy, pk=pk)
        label = str(obj)
        obj.delete()
        _log_action(request, "DELETE FunctionalStrategy", label)
    return redirect("strategic:functional_strategies")


def org_unit_add(request):
    """افزودن یک «مدیریت مستقل» یا «معاونت» جدید به ردیف بالای چارت سازمانی."""
    if request.method == "POST" and _has_perm(request, "strategic.add_orgunit"):
        name = request.POST.get("name", "").strip()
        kind = request.POST.get("kind", "deputy")
        if kind not in dict(OrgUnit.KIND_CHOICES):
            kind = "deputy"
        if name:
            if OrgUnit.objects.filter(name=name).exists():
                messages.error(request, "واحدی با همین نام از قبل وجود دارد.")
            else:
                next_order = OrgUnit.objects.filter(kind=kind).count()
                OrgUnit.objects.create(name=name, kind=kind, order=next_order)
                _log_action(request, "CREATE OrgUnit", name)
    return redirect("strategic:functional_strategies")


def org_unit_delete(request, pk):
    """حذف یک واحد سطح بالای چارت سازمانی — فقط وقتی هیچ استراتژی وظیفه‌ای‌ای به آن وصل نباشد."""
    if request.method == "POST" and _has_perm(request, "strategic.delete_orgunit"):
        obj = get_object_or_404(OrgUnit, pk=pk)
        label = str(obj)
        if obj.functional_strategies.exists() or obj.managements.exists() or obj.okr_objectives.exists():
            messages.error(
                request,
                f"«{label}» قابل حذف نیست چون استراتژی وظیفه‌ای، مدیریت یا هدف OKR به آن وصل است؛ "
                "ابتدا آن‌ها را حذف یا به واحد دیگری منتقل کنید.",
            )
        else:
            obj.delete()
            _log_action(request, "DELETE OrgUnit", label)
    return redirect("strategic:functional_strategies")


def _fs_objective_label(o):
    """برچسب یکتا و قابل‌خواندن برای یک هدف نقشه استراتژیک — چون کد (مثل F1) به‌تنهایی
    یکتا نیست (هر کسب‌وکار شماره‌گذاری مستقل خودش را دارد)، کسب‌وکار هم در برچسب می‌آید."""
    bu_name = o.business_unit.name if o.business_unit else "بدون کسب‌وکار"
    return f"{o.code} — [{bu_name}] {o.title}"


_FS_EXCEL_HEADERS = [
    "شناسه", "معاونت / واحد سازمانی", "مدیریت", "ترتیب در مدیریت",
    "عنوان استراتژی وظیفه‌ای", "مبنا / استناد",
    "اهداف نقشه استراتژیک مرتبط",
]


def functional_strategy_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:functional_strategies")

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "استراتژی‌های وظیفه‌ای"
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="1B2430", end_color="1B2430", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col, title in enumerate(_FS_EXCEL_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    qs = (
        FunctionalStrategy.objects.all()
        .select_related("org_unit")
        .prefetch_related("linked_objectives", "linked_objectives__business_unit")
        .order_by("org_unit__kind", "org_unit__order", "management", "order")
    )
    def _clean_line_endings(s):
        # از نوشتن \r خام در فایل اکسل خودداری می‌کنیم تا اکسل هنگام باز/ذخیره‌ی
        # فایل آن را به رشته‌ی تحت‌اللفظی «_x000D_» تبدیل نکند (نگاه کنید به _fs_s).
        return (s or "").replace("\r\n", "\n").replace("\r", "\n")

    for row_i, fs in enumerate(qs, start=2):
        obj_label = "؛ ".join(_fs_objective_label(o) for o in fs.linked_objectives.all())
        values = [
            fs.pk, fs.org_unit.name, fs.management, fs.order,
            fs.title, _clean_line_endings(fs.basis), obj_label,
        ]
        for col, val in enumerate(values, start=1):
            ws.cell(row=row_i, column=col, value=val)

    widths = [10, 26, 22, 12, 50, 28, 60]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    _log_action(request, "EXPORT FunctionalStrategy Excel", f"{qs.count()} ردیف")
    response = HttpResponse(
        buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="estratezhi-vazifeh-ei.xlsx"'
    return response


def _fs_s(v):
    """رشته‌ی سلول اکسل را تمیز می‌کند. اکسل گاهی خط‌های نویسه‌ی carriage-return
    (\\r) داخل متن‌های چندخطی را هنگام باز/ذخیره‌کردن فایل به رشته‌ی تحت‌اللفظی
    «_x000D_» تبدیل می‌کند (یک ایراد شناخته‌شده‌ی سازگاری اکسل/XML) — بدون این
    نرمال‌سازی، این پرانتزها به‌اشتباه به‌عنوان «تغییر واقعی» در دیف نمایش داده
    می‌شوند. \\r\\n و \\r هم به \\n یکسان‌سازی می‌شوند تا با متن ذخیره‌شده در
    دیتابیس (که همیشه \\n خالص دارد) قابل مقایسه باشد."""
    if v is None:
        return ""
    s = str(v).replace("_x000D_", "\n").replace("\r\n", "\n").replace("\r", "\n")
    return s.strip()


def _fs_i(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _fs_import_tmp_path(token):
    tmp_dir = os.path.join(settings.BASE_DIR, "tmp_imports")
    os.makedirs(tmp_dir, exist_ok=True)
    return os.path.join(tmp_dir, f"fs_{token}.xlsx")


def _fs_parse_import_sheet(ws):
    """فایل اکسل را می‌خواند و برای هر ردیف معتبر یک دیکشنری آماده‌ی مقایسه/ذخیره
    برمی‌گرداند. هیچ‌چیزی در دیتابیس نوشته نمی‌شود — فقط parse خام."""
    org_units_by_name = {u.name: u for u in OrgUnit.objects.all()}
    objectives_by_label = {
        _fs_objective_label(o): o
        for o in StrategicObjective.objects.select_related("business_unit").all()
    }
    objectives_by_code = {}
    for o in StrategicObjective.objects.all():
        objectives_by_code.setdefault(o.code, []).append(o)

    def _resolve_objectives(cell_text):
        out = []
        for piece in _fs_s(cell_text).split("؛"):
            label = piece.strip()
            if not label:
                continue
            obj = objectives_by_label.get(label)
            if not obj:
                code = label.split("—")[0].strip()
                candidates = objectives_by_code.get(code, [])
                if len(candidates) == 1:
                    obj = candidates[0]
            if obj:
                out.append(obj)
        return out

    # ستون‌ها از روی عنوان سرستون پیدا می‌شوند (ستون «شرح» دیگر استفاده نمی‌شود و اگر
    # در فایل‌های قدیمی باشد نادیده گرفته می‌شود)؛ اگر سرستون شناسایی نشد، چیدمان جدید فرض می‌شود.
    header = [_fs_s(c) for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True), [])]
    def _col(prefix, default):
        for i, h in enumerate(header):
            if h.startswith(prefix):
                return i
        return default
    c_id, c_org, c_mgmt, c_order = _col("شناسه", 0), _col("معاونت", 1), _col("مدیریت", 2), _col("ترتیب", 3)
    c_title, c_basis, c_obj = _col("عنوان", 4), _col("مبنا", 5), _col("اهداف", 6)

    def _cell(row, i):
        return row[i] if 0 <= i < len(row) else None

    parsed_rows, skipped = [], 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not _cell(row, c_title):
            skipped += 1
            continue
        record_id = _fs_i(_cell(row, c_id), None)
        org_unit = org_units_by_name.get(_fs_s(_cell(row, c_org)))
        if not org_unit:
            skipped += 1
            continue
        parsed_rows.append({
            "record_id": record_id,
            "org_unit": org_unit,
            "management": _fs_s(_cell(row, c_mgmt)),
            "order": _fs_i(_cell(row, c_order), 0),
            "title": _fs_s(_cell(row, c_title)),
            "basis": _fs_s(_cell(row, c_basis)),
            "objectives": _resolve_objectives(_cell(row, c_obj)),
        })
    return parsed_rows, skipped


_FS_DIFF_FIELDS = [
    ("org_unit_name", "معاونت / واحد سازمانی"),
    ("management", "مدیریت"),
    ("order", "ترتیب در مدیریت"),
    ("title", "عنوان استراتژی وظیفه‌ای"),
    ("basis", "مبنا / استناد"),
    ("objectives_label", "اهداف نقشه استراتژیک مرتبط"),
]


def _fs_row_snapshot(r):
    """نمایش قابل‌مقایسه‌ی یک ردیف parse‌شده (برای دیف با رکورد موجود)."""
    return {
        "org_unit_name": r["org_unit"].name,
        "management": r["management"],
        "order": r["order"],
        "title": r["title"],
        "basis": r["basis"],
        "objectives_label": "؛ ".join(_fs_objective_label(o) for o in r["objectives"]),
    }


def _fs_existing_snapshot(fs):
    # همان نرمال‌سازی _fs_s (یکسان‌سازی \r\n/\r به \n) روی مقدار موجود در دیتابیس هم
    # اعمال می‌شود، وگرنه رکوردهایی که قبلاً با خط‌جدید ویندوزی (\r\n) ثبت شده‌اند
    # همیشه به‌اشتباه «تغییریافته» نشان داده می‌شوند، حتی وقتی فایل اکسل دست‌نخورده است.
    return {
        "org_unit_name": fs.org_unit.name,
        "management": fs.management,
        "order": fs.order,
        "title": _fs_s(fs.title),
        "basis": _fs_s(fs.basis),
        "objectives_label": "؛ ".join(_fs_objective_label(o) for o in fs.linked_objectives.all()),
    }


def _fs_diff_import_rows(parsed_rows):
    """پیش‌نمایش «قبل → بعد»: کدام ردیف‌ها جدیدند، کدام به‌روز می‌شوند (با فهرست
    دقیق فیلدهای تغییریافته) و چند ردیف بدون تغییر است."""
    existing_by_pk = {fs.pk: fs for fs in FunctionalStrategy.objects.select_related("org_unit").prefetch_related("linked_objectives", "linked_objectives__business_unit")}
    new_items, updated_items, unchanged_count = [], [], 0

    for r in parsed_rows:
        new_snap = _fs_row_snapshot(r)
        existing = existing_by_pk.get(r["record_id"]) if r["record_id"] else None
        if not existing:
            new_items.append({
                "title": r["title"], "management": r["management"],
                "org_unit_name": r["org_unit"].name, "basis": r["basis"],
                "objectives_label": new_snap["objectives_label"],
            })
            continue

        old_snap = _fs_existing_snapshot(existing)
        changes = [
            (label, old_snap[key], new_snap[key])
            for key, label in _FS_DIFF_FIELDS
            if str(old_snap[key]) != str(new_snap[key])
        ]
        if changes:
            updated_items.append({"pk": existing.pk, "title": r["title"] or existing.title, "changes": changes})
        else:
            unchanged_count += 1

    return new_items, updated_items, unchanged_count


def functional_strategy_import(request):
    """قدم اول: فایل اکسل را می‌خواند، با اطلاعات فعلی سامانه مقایسه می‌کند و یک
    صفحه‌ی پیش‌نمایش («قبل → بعد») نشان می‌دهد — هنوز هیچ‌چیزی در دیتابیس
    نوشته نمی‌شود. تأیید نهایی با functional_strategy_import_apply انجام می‌شود."""
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:functional_strategies")
    if request.method != "POST" or not request.FILES.get("excel_file"):
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:functional_strategies")

    import openpyxl

    uploaded = request.FILES["excel_file"]
    file_bytes = uploaded.read()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        ws = wb.active
    except Exception:
        messages.error(request, "فایل اکسل قابل خواندن نیست. لطفاً فرمت را بررسی کنید.")
        return redirect("strategic:functional_strategies")

    parsed_rows, skipped = _fs_parse_import_sheet(ws)
    new_items, updated_items, unchanged_count = _fs_diff_import_rows(parsed_rows)

    if not new_items and not updated_items:
        messages.info(request, "هیچ تغییری در این فایل نسبت به اطلاعات فعلی سامانه پیدا نشد؛ چیزی برای اعمال وجود ندارد.")
        return redirect("strategic:functional_strategies")

    old_token = request.session.get("fs_import_pending_token")
    if old_token:
        old_path = _fs_import_tmp_path(old_token)
        if os.path.exists(old_path):
            os.remove(old_path)

    token = uuid.uuid4().hex
    with open(_fs_import_tmp_path(token), "wb") as f:
        f.write(file_bytes)
    request.session["fs_import_pending_token"] = token

    return render(request, "strategic/functional_strategy_import_preview.html", {
        "active_page": "functional_strategies",
        "token": token, "original_filename": uploaded.name,
        "new_items": new_items, "updated_items": updated_items,
        "unchanged_count": unchanged_count, "skipped": skipped,
    })


@login_required
def functional_strategy_import_apply(request):
    """قدم دوم (تأیید نهایی): فایل موقتی که در قدم پیش‌نمایش ذخیره شده بود را
    واقعاً در دیتابیس می‌نویسد."""
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:functional_strategies")
    if request.method != "POST":
        return redirect("strategic:functional_strategies")

    token = request.POST.get("token", "")
    if not token or token != request.session.get("fs_import_pending_token"):
        messages.error(request, "این پیش‌نمایش دیگر معتبر نیست (شاید منقضی شده). لطفاً دوباره فایل اکسل را انتخاب کنید.")
        return redirect("strategic:functional_strategies")

    tmp_path = _fs_import_tmp_path(token)
    if not os.path.exists(tmp_path):
        messages.error(request, "فایل موقت پیدا نشد؛ لطفاً دوباره فایل اکسل را وارد کنید.")
        return redirect("strategic:functional_strategies")

    import openpyxl
    with open(tmp_path, "rb") as f:
        wb = openpyxl.load_workbook(f, data_only=True)
    ws = wb.active

    parsed_rows, skipped = _fs_parse_import_sheet(ws)
    created, updated = 0, 0
    for r in parsed_rows:
        defaults = dict(
            org_unit=r["org_unit"], management=r["management"], order=r["order"],
            title=r["title"], basis=r["basis"],
        )
        existing = FunctionalStrategy.objects.filter(pk=r["record_id"]).first() if r["record_id"] else None
        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            existing.linked_objectives.set(r["objectives"])
            updated += 1
        else:
            obj = FunctionalStrategy.objects.create(**defaults)
            obj.linked_objectives.set(r["objectives"])
            created += 1

    try:
        os.remove(tmp_path)
    except OSError:
        pass
    request.session.pop("fs_import_pending_token", None)

    _log_action(request, "IMPORT FunctionalStrategy Excel", f"{created} جدید، {updated} به‌روزشده، {skipped} رد‌شده")
    messages.success(
        request,
        f"وارد کردن انجام شد: {created} ردیف جدید، {updated} به‌روزرسانی‌شده. {skipped} ردیف رد شد "
        "(عنوان خالی یا نام معاونت/واحد سازمانی نامعتبر).",
    )
    return redirect("strategic:functional_strategies")


@login_required
def functional_strategy_import_cancel(request):
    token = request.session.get("fs_import_pending_token")
    if token:
        tmp_path = _fs_import_tmp_path(token)
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        request.session.pop("fs_import_pending_token", None)
    messages.info(request, "وارد کردن لغو شد؛ هیچ تغییری اعمال نشد.")
    return redirect("strategic:functional_strategies")


# ---------------- اهداف و نتایج کلیدی (OKR) ----------------

_OKR_PREFETCH = ("key_results__kpi_links__operational_kpi", "key_results__kpi_links__company_kpi",
                 "key_results__operational_kpi", "key_results__company_kpi")


@guest_gate('okr')
def okr_page(request):
    """صفحه OKR — شرکت ← معاونت ← مدیریت. هدف/عملکرد هر نتیجه کلیدی همان لحظه از شاخص سیستم
    (هدف و عملکرد ۱۴۰۵) خوانده می‌شود؛ هر نتیجه کلیدی وزن دارد."""
    from strategic.models import OKRObjective, OKRKeyResult

    objs = list(
        OKRObjective.objects.select_related("org_unit").filter(level__in=("company", "management"))
        .prefetch_related(*_OKR_PREFETCH)
        .order_by("order", "code")
    )

    def link_json(l):
        k = l.kpi
        macro = bool(l.company_kpi_id and not l.operational_kpi_id)
        return {
            "id": l.pk, "kid": (f"m{l.company_kpi_id}" if macro else f"o{l.operational_kpi_id}"),
            "c": l.kpi_code, "t": l.kpi_title, "kd": "macro" if macro else "op",
            "tr": l.operational_kpi_id or (l.company_kpi.source_operational_kpi_id if l.company_kpi_id else None),
            "u": k.unit if k else "", "lo": l.lower_is_better, "w": l.weight,
            "tg": l.target, "ac": l.actual, "p": l.pct,
        }

    def kr_json(kr):
        return {
            "id": kr.pk, "c": kr.code, "t": kr.title, "d": kr.display_title,
            "f": [kr.ft_w1, kr.ft_v1, kr.ft_w2, kr.ft_v2, kr.ft_unit],
            "ks": [link_json(l) for l in kr.links if l.kpi],
            "p": kr.pct, "w": kr.weight,
        }

    def obj_json(o):
        return {
            "id": o.pk, "c": o.code, "t": o.title, "w": o.scorecard_weight,
            "krs": [kr_json(kr) for kr in o.key_results.all()],
        }

    company = [obj_json(o) for o in objs if o.level == "company"]
    unit_objs, mgmt_objs = {}, {}
    for o in objs:
        if o.level == "management" and o.org_unit_id:  # اهداف سطح معاونت دیگر نمایش داده نمی‌شوند
            mgmt_objs.setdefault(o.management_ref_id, []).append(obj_json(o))

    from strategic.models import Management
    mgmts_by_unit = {}
    for m in Management.objects.all():
        mgmts_by_unit.setdefault(m.org_unit_id, []).append(m)
    units = []
    for u in OrgUnit.objects.all().order_by("kind", "order", "name"):
        units.append({
            "id": u.pk, "name": u.name, "ind": u.kind == "ceo_direct",
            "objectives": unit_objs.get(u.pk, []),
            "managements": [
                {"id": m.pk, "name": m.name, "w": m.scorecard_weight, "objectives": mgmt_objs.get(m.pk, [])}
                for m in mgmts_by_unit.get(u.pk, [])
            ],
        })

    can_edit = _has_perm(request, "strategic.change_okrobjective")
    kpi_options = []
    if can_edit:
        for k in OperationalKPI.objects.all().order_by("code"):
            kpi_options.append({"id": f"o{k.pk}", "t": f"{k.code} — {k.title}"})
        for k in CompanyKPI.objects.all().order_by("order"):
            kpi_options.append({"id": f"m{k.pk}", "t": f"{k.code} (کلان) — {k.name}"})

    return render(request, "strategic/okr.html", {
        "active_page": "okr",
        "okr_json": json.dumps({"company": company, "units": units}, ensure_ascii=False),
        "kpi_options_json": json.dumps(kpi_options, ensure_ascii=False),
        "can_edit": can_edit,
    })


@login_required
def okr_save(request):
    """ذخیره تغییرات صفحه OKR (JSON). نیازمند دسترسی ویرایش بخش OKR."""
    from strategic.models import OKRObjective, OKRKeyResult
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "method"}, status=405)
    if not _has_perm(request, "strategic.change_okrobjective"):
        return JsonResponse({"ok": False, "error": "دسترسی ندارید."}, status=403)
    try:
        d = json.loads(request.body.decode("utf-8"))
    except ValueError:
        return JsonResponse({"ok": False, "error": "داده نامعتبر."}, status=400)

    act = d.get("action")

    def clean_w(v):
        try:
            return max(0, min(int(float(v)), 100))
        except (TypeError, ValueError):
            return 100

    def set_ft(kr, d):
        """متن «از … به …» (فقط نمایشی) ته عنوان KR."""
        f = d.get("ft")
        if not isinstance(f, (list, tuple)) or len(f) != 5:
            return
        w1, v1, w2, v2, u = [str(x or "").strip() for x in f]
        kr.ft_w1, kr.ft_v1, kr.ft_w2, kr.ft_v2, kr.ft_unit = w1[:30], v1[:60], w2[:30], v2[:60], u[:40]
        kr.save(update_fields=["ft_w1", "ft_v1", "ft_w2", "ft_v2", "ft_unit"])

    def set_links(kr, kpis):
        """فهرست شاخص‌های KR را با فهرست تازه [{kid, w, lo}] جایگزین می‌کند."""
        from strategic.models import OKRKeyResultKPI
        kr.kpi_links.all().delete()
        seen, n = set(), 0
        for it in (kpis or []):
            kid = str(it.get("kid") or "")
            if not kid or kid in seen or kid[0] not in "om":
                continue
            seen.add(kid)
            op = OperationalKPI.objects.filter(pk=kid[1:]).first() if kid[0] == "o" else None
            co = CompanyKPI.objects.filter(pk=kid[1:]).first() if kid[0] == "m" else None
            if not (op or co):
                continue
            n += 1
            OKRKeyResultKPI.objects.create(
                key_result=kr, operational_kpi=op, company_kpi=co,
                lower_is_better=bool(it.get("lo")), weight=clean_w(it.get("w", 100)), order=n)
        kr.sync_legacy()

    if act == "kr_update":
        kr = get_object_or_404(OKRKeyResult, pk=d.get("id"))
        if "weight" in d:
            kr.weight = clean_w(d["weight"])
        if "title" in d and str(d["title"]).strip():
            kr.title = str(d["title"]).strip()[:500]
        kr.save(update_fields=["weight", "title"])
        set_ft(kr, d)
        if "kpis" in d:
            set_links(kr, d["kpis"])
    elif act == "kr_add":
        o = get_object_or_404(OKRObjective, pk=d.get("objective"))
        title = str(d.get("title", "")).strip()
        if not title:
            return JsonResponse({"ok": False, "error": "عنوان لازم است."}, status=400)
        n = o.key_results.count() + 1
        kr = OKRKeyResult.objects.create(objective=o, code=f"{o.code}-K{n}", title=title[:500],
                                         weight=clean_w(d.get("weight", 100)), order=n)
        set_links(kr, d.get("kpis"))
        set_ft(kr, d)
    elif act == "kr_delete":
        get_object_or_404(OKRKeyResult, pk=d.get("id")).delete()
    elif act == "link_weight":
        from strategic.models import OKRKeyResultKPI
        l = get_object_or_404(OKRKeyResultKPI, pk=d.get("id"))
        l.weight = clean_w(d.get("weight"))
        l.save(update_fields=["weight"])
    elif act == "obj_update":
        o = get_object_or_404(OKRObjective, pk=d.get("id"))
        fields = []
        title = str(d.get("title", "")).strip()
        if title:
            o.title = title[:500]
            fields.append("title")
        if "weight" in d:
            w = d.get("weight")
            o.scorecard_weight = None if w in (None, "") else clean_w(w)
            fields.append("scorecard_weight")
        if fields:
            o.save(update_fields=fields)
    elif act == "obj_add":
        title = str(d.get("title", "")).strip()
        level = d.get("level")
        if not title or level not in ("company", "deputy", "management"):
            return JsonResponse({"ok": False, "error": "داده ناقص."}, status=400)
        unit = OrgUnit.objects.filter(pk=d.get("unit")).first() if level != "company" else None
        mg = ""
        if level == "management":
            from strategic.models import Management
            mo = Management.objects.filter(pk=d.get("mgmt_id")).first()
            if not mo:
                return JsonResponse({"ok": False, "error": "مدیریت پیدا نشد."}, status=400)
            unit, mg = mo.org_unit, mo.name
        prefix = {"company": "C", "deputy": "D", "management": "M"}[level]
        n = OKRObjective.objects.filter(level=level).count() + 1
        code = f"{prefix}{n}"
        while OKRObjective.objects.filter(code=code).exists():
            n += 1
            code = f"{prefix}{n}"
        OKRObjective.objects.create(level=level, code=code, title=title[:500], org_unit=unit, management=mg, order=n)
    elif act == "mgmt_rename":
        from strategic.models import Management
        mo = get_object_or_404(Management, pk=d.get("id"))
        new = str(d.get("name", "")).strip()[:200]
        if not new:
            return JsonResponse({"ok": False, "error": "نام لازم است."}, status=400)
        clash = [x for x in Management.objects.filter(org_unit=mo.org_unit).exclude(pk=mo.pk)
                 if _okr_norm(x.name) == _okr_norm(new)]
        if clash:
            return JsonResponse({"ok": False, "error": "مدیریتی با این نام زیر همین معاونت هست."}, status=400)
        mo.name = new
        mo.save()
    elif act == "mgmt_add":
        from strategic.models import Management
        unit = get_object_or_404(OrgUnit, pk=d.get("unit"))
        nm = str(d.get("name", "")).strip()[:200]
        if not nm:
            return JsonResponse({"ok": False, "error": "نام لازم است."}, status=400)
        before = Management.objects.filter(org_unit=unit).count()
        mo = Management.resolve(unit.pk, nm)
        if Management.objects.filter(org_unit=unit).count() == before:
            return JsonResponse({"ok": False, "error": "این مدیریت از قبل هست."}, status=400)
    elif act == "mgmt_weight":
        from strategic.models import Management
        mo = get_object_or_404(Management, pk=d.get("id"))
        w = d.get("weight")
        mo.scorecard_weight = None if w in (None, "") else clean_w(w)
        mo.save(update_fields=["scorecard_weight"])
    elif act == "obj_delete":
        get_object_or_404(OKRObjective, pk=d.get("id")).delete()
    else:
        return JsonResponse({"ok": False, "error": "عملیات نامعتبر."}, status=400)
    _log_action(request, f"OKR {act}", json.dumps(d, ensure_ascii=False)[:200])
    return JsonResponse({"ok": True})


def _okr_norm(s):
    from strategic.models import _norm_name
    return _norm_name(s)


def _okr_fmt(v):
    if v is None:
        return "—"
    return f"{v:,.0f}" if abs(v) >= 100 else (f"{v:.1f}".rstrip("0").rstrip("."))


def _okr_wavg(krs):
    s = w = 0
    for kr in krs:
        p = kr.pct
        if p is not None and kr.weight > 0:
            s += min(p, 100) * kr.weight
            w += kr.weight
    return round(s / w) if w else None


def _okr_obj_avg(pairs):
    """pairs = [(درصد هدف یا None, وزن هدف یا None)] برای همه‌ی اهداف یک مالک (شرکت/معاونت/مدیریت).
    اگر وزن همه‌ی اهداف ثبت شده و جمعشان > ۰ باشد میانگین وزنی، وگرنه میانگین ساده (اهداف بدون داده کنار می‌روند)."""
    use_w = bool(pairs) and all(w is not None for _, w in pairs) and sum(w for _, w in pairs) > 0
    s = t = 0.0
    for p, w in pairs:
        if p is None:
            continue
        wt = w if use_w else 1
        s += p * wt
        t += wt
    return round(s / t) if t else None


@login_required
def okr_export(request):
    if not request.user.is_superuser:
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:okr")
    from strategic.okr_io import export_workbook
    buf = io.BytesIO()
    export_workbook().save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="OKR-fanoos.xlsx"'
    return resp


@login_required
def okr_import(request):
    """ورود OKR از اکسل — همه‌ی OKRهای فعلی را با محتوای فایل جایگزین می‌کند."""
    if not request.user.is_superuser or request.method != "POST":
        messages.error(request, "این عملیات فقط برای مدیر سیستم مجاز است.")
        return redirect("strategic:okr")
    import openpyxl
    from strategic.okr_io import import_workbook, OKRImportError
    f = request.FILES.get("file")
    if not f:
        messages.error(request, "فایلی انتخاب نشده است.")
        return redirect("strategic:okr")
    try:
        wb = openpyxl.load_workbook(f, data_only=True)
        s = import_workbook(wb)
    except OKRImportError as e:
        messages.error(request, str(e))
        return redirect("strategic:okr")
    except Exception as e:
        messages.error(request, f"فایل خوانده نشد: {e}")
        return redirect("strategic:okr")
    _log_action(request, "IMPORT OKR", f"{s}")
    messages.success(request, f"OKR جایگزین شد: {s['obj']} هدف، {s['kr']} نتیجه کلیدی ({s['nokpi']} مورد بدون شاخص).")
    return redirect("strategic:okr")


@guest_gate('okr')
def okr_print(request):
    """نسخه چاپی OKR. پارامترها: s=company|unit|mg|all ، u=شناسه واحد ، m=نام مدیریت."""
    from strategic.models import OKRObjective
    scope = request.GET.get("s", "all")
    uid = request.GET.get("u")
    mg = request.GET.get("m", "")
    objs = list(
        OKRObjective.objects.select_related("org_unit", "parent")
        .prefetch_related(*_OKR_PREFETCH)
        .order_by("org_unit__kind", "org_unit__order", "management", "order", "code")
    )

    def block(o):
        krs = list(o.key_results.all())
        par = o.parent
        return {
            "o": o, "pct": _okr_wavg(krs),
            "w": o.scorecard_weight,
            "krs": [{"kr": k, "pct": k.pct, "multi": len([l for l in k.links if l.kpi]) > 1,
                     "tg": _okr_fmt(k.target), "ac": _okr_fmt(k.actual),
                     "links": [{"l": l, "tg": _okr_fmt(l.target), "ac": _okr_fmt(l.actual)} for l in k.links if l.kpi]}
                    for k in krs],
        }

    sections = []

    def sec(title, sub, items):
        if not items:
            return
        sections.append({"title": title, "sub": sub, "avg": _okr_obj_avg([(b["pct"], b["w"]) for b in items]), "items": items})

    def want_unit(o):
        return uid is None or str(o.org_unit_id) == str(uid)

    if scope in ("all", "company"):
        sec("اهداف و نتایج کلیدی شرکت", "سطح شرکت", [block(o) for o in objs if o.level == "company"])
    if scope in ("all", "unit", "mg"):
        units, seen = [], set()
        for o in objs:
            if o.org_unit_id and o.org_unit_id not in seen and want_unit(o):
                seen.add(o.org_unit_id)
                units.append(o.org_unit)
        for u in units:
            names = sorted({o.management for o in objs if o.level == "management" and o.org_unit_id == u.pk})
            for n in names:
                if scope == "mg" and mg and n != mg:
                    continue
                sec(n, f"سطح مدیریت — {u.name}",
                    [block(o) for o in objs if o.level == "management" and o.org_unit_id == u.pk and o.management == n])
    return render(request, "strategic/okr_print.html", {"sections": sections})
