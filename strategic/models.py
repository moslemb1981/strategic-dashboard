import re
from django.db import models
from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import mark_safe


class Study(models.Model):
    STATUS_CHOICES = [
        ("planned", "برنامه‌ریزی‌شده"),
        ("progress", "در حال انجام"),
        ("done", "تکمیل‌شده"),
    ]

    title = models.CharField(max_length=300, verbose_name="عنوان مطالعه")
    field = models.CharField(max_length=100, verbose_name="حوزه", blank=True, default="عمومی")
    date = models.CharField(max_length=20, verbose_name="تاریخ (شمسی)", blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="planned", verbose_name="وضعیت")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "مطالعه"
        verbose_name_plural = "مطالعات"

    def __str__(self):
        return self.title


class Initiative(models.Model):
    STATUS_CHOICES = [
        ("in_progress", "در حال اجرا"),
        ("deviation", "توقف"),
        ("done", "تکمیل‌شده"),
    ]
    TYPE_CHOICES = [
        ("project", "پروژه"),
        ("action", "اقدام"),
    ]
    STATUS_COLOR = {
        "in_progress": "bar-yellow",
        "deviation": "bar-red",
        "done": "bar-green",
    }
    STATUS_HEX = {
        "in_progress": "#C9A227",
        "deviation": "#B0413E",
        "done": "#3E7A52",
    }

    code = models.CharField(max_length=30, blank=True, verbose_name="کد پروژه")
    title = models.CharField(max_length=300, verbose_name="عنوان پروژه")
    item_type = models.CharField(max_length=10, choices=TYPE_CHOICES, default="project", verbose_name="نوع")
    owner = models.CharField(max_length=150, verbose_name="واحد مسئول", blank=True)
    start_date = models.DateField(verbose_name="تاریخ شروع")
    end_date = models.DateField(verbose_name="تاریخ پایان")
    progress = models.PositiveSmallIntegerField(default=0, verbose_name="پیشرفت (٪)")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="in_progress", verbose_name="وضعیت")
    business_unit = models.ForeignKey(
        "BusinessUnit", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="initiatives", verbose_name="کسب‌وکار",
    )
    work_group = models.CharField(max_length=150, blank=True, verbose_name="کارگروه")
    division = models.CharField(max_length=150, blank=True, verbose_name="معاونت")
    project_manager = models.CharField(max_length=150, blank=True, verbose_name="مدیر پروژه")
    objectives = models.ManyToManyField(
        "StrategicObjective", blank=True, related_name="initiatives",
        verbose_name="اهداف استراتژیک مرتبط",
    )
    source_kpi = models.ManyToManyField(
        "CompanyKPI", blank=True, related_name="initiatives", verbose_name="شاخص‌های مبنا (اختیاری)",
    )
    source_operational_kpi = models.ManyToManyField(
        "OperationalKPI", blank=True, related_name="initiatives", verbose_name="شاخص‌های عملیاتی مبنا (اختیاری)",
    )
    source_tows = models.ManyToManyField(
        "TOWSStrategy", blank=True, related_name="initiatives", verbose_name="راهبردهای TOWS مبنا (اختیاری)",
    )
    source_risk = models.ManyToManyField(
        "Risk", blank=True, related_name="initiatives", verbose_name="ریسک‌های مبنا (اختیاری)",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_date"]
        verbose_name = "ابتکار"
        verbose_name_plural = "ابتکارات"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if self.status == "done" and self.progress != 100:
            self.progress = 100
            update_fields = kwargs.get("update_fields")
            if update_fields is not None and "progress" not in update_fields:
                kwargs["update_fields"] = list(update_fields) + ["progress"]
        super().save(*args, **kwargs)

    @property
    def bar_class(self):
        return self.STATUS_COLOR.get(self.status, "bar-blue")

    @property
    def status_hex(self):
        return self.STATUS_HEX.get(self.status, "#2E5C8A")

    @property
    def traced_origins(self):
        """ردیابی خودکار (فقط نمایشی، بدون رابطه‌ی دیتابیسی جدید): از راهبرد TOWS مبنا،
        به موارد SWOT مبنای همون راهبرد، تا منبع اصلی هرکدوم (PESTEL/Porter/ذینفع/
        McKinsey 7S/زنجیره ارزش/سناریو) — همه از قبل توی سامانه وصل بودن."""
        seen = set()
        origins = []
        for tows in self.source_tows.all():
            for si in tows.source_items.all():
                source_type, source_detail = si.source_full_detail
                if not source_type:
                    continue
                key = (tows.pk, si.pk)
                if key in seen:
                    continue
                seen.add(key)
                origins.append({
                    "tows": tows, "swot_item": si,
                    "source_type": source_type, "source_detail": source_detail,
                })
        return origins

    @property
    def traced_origins_hover_text(self):
        """متن هاور حرفه‌ای و سلسله‌مراتبی برای «ردیابی خودکار منشأ» — گروه‌بندی‌شده
        بر اساس راهبرد TOWS (تا تکرار نشه)، با مسیر کامل: راهبرد ← منشأ SWOT ← ریشه‌ی
        اصلی (با نوع منبع مشخص: PESTEL/Porter/ذی‌نفع/سناریو/McKinsey 7S/زنجیره ارزش)."""
        origins = self.traced_origins
        if not origins:
            return ""
        by_tows = {}
        order = []
        for o in origins:
            tows = o["tows"]
            if tows.pk not in by_tows:
                by_tows[tows.pk] = {"tows": tows, "items": []}
                order.append(tows.pk)
            by_tows[tows.pk]["items"].append(o)

        blocks = []
        for pk in order:
            group = by_tows[pk]
            tows = group["tows"]
            lines = [f"📍 راهبرد {tows.get_category_display()}: {tows.text.splitlines()[0][:90]}"]
            for o in group["items"]:
                si = o["swot_item"]
                lines.append(f"   └─ برخاسته از ({si.get_category_display()} SWOT): {si.text[:80]}")
                lines.append(f"        └─ ریشه در {o['source_type']}: {o['source_detail'][:100]}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)


class Risk(models.Model):
    LEVEL_CHOICES = [(1, "۱ - بسیار کم"), (2, "۲ - کم"), (3, "۳ - متوسط"), (4, "۴ - زیاد"), (5, "۵ - بسیار زیاد")]
    CATEGORY_CHOICES = [
        ("ops", "زنجیره تأمین/عملیاتی"), ("mkt", "بازار و رقابت"), ("fin", "مالی و ارزی"),
        ("legal", "انطباق و قانونی"), ("it", "فناوری اطلاعات"), ("hr", "منابع انسانی"),
    ]
    CATEGORY_COLOR = {"ops": "#1183c9", "mkt": "#d6402f", "fin": "#0f8a6a",
                       "legal": "#d08a1f", "it": "#17a3a3", "hr": "#7b5cd6"}
    RESPONSE_CHOICES = [
        ("mitigate", "کاهش (Mitigate)"), ("transfer", "انتقال (Transfer)"),
        ("accept", "پذیرش (Accept)"), ("avoid", "اجتناب (Avoid)"),
    ]
    TREND_CHOICES = [("up", "افزایشی"), ("down", "کاهشی"), ("flat", "پایدار")]

    title = models.CharField(max_length=300, verbose_name="عنوان ریسک")
    cause = models.TextField(blank=True, verbose_name="منشأ/علت بروز ریسک")
    consequence = models.TextField(blank=True, verbose_name="پیامد ریسک")
    owner = models.CharField(max_length=150, verbose_name="مسئول ریسک/پروژه", blank=True)
    category = models.CharField(max_length=10, choices=CATEGORY_CHOICES, default="ops", verbose_name="دسته‌بندی")

    # ارزیابی ریسک — طبق فایل رسمی شرکت، فقط یک ارزیابی (نه سه‌لایه)
    likelihood = models.DecimalField(max_digits=3, decimal_places=2, default=3, verbose_name="احتمال رخداد (P)")
    impact = models.DecimalField(max_digits=3, decimal_places=2, default=3, verbose_name="شدت اثر (R)")

    response_strategy = models.CharField(max_length=10, choices=RESPONSE_CHOICES, default="mitigate", verbose_name="راهبرد پاسخ")
    trend = models.CharField(max_length=5, choices=TREND_CHOICES, default="flat", verbose_name="روند نسبت به دوره قبل")
    kri = models.CharField(max_length=200, blank=True, verbose_name="شاخص کلیدی ریسک (KRI)")
    mitigation = models.TextField(verbose_name="اقدامات کنترلی (هر خط یک مورد)", blank=True)
    linked_objective = models.ForeignKey(
        "StrategicObjective", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="risks", verbose_name="هدف استراتژیک تهدیدشده",
    )
    related_swot_items = models.ManyToManyField(
        "SWOTItem", blank=True, related_name="risks", verbose_name="منشأ (تهدید/ضعف SWOT)",
        limit_choices_to={"category__in": ["t", "w"]},
    )
    related_scenario = models.ManyToManyField(
        "Scenario", blank=True, related_name="risks", verbose_name="سناریوهای مرتبط",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "ریسک"
        verbose_name_plural = "ریسک‌ها"

    def __str__(self):
        return self.title

    @staticmethod
    def _zone_of(score):
        if score >= 15:
            return "crit"
        if score >= 10:
            return "high"
        if score >= 5:
            return "med"
        return "low"

    @property
    def residual_score(self):
        """امتیاز ریسک (RPN) = احتمال × شدت اثر، طبق فایل رسمی."""
        return round(float(self.likelihood) * float(self.impact), 2)

    # نگه‌داری برای سازگاری با کدهای قبلی که severity_sum را صدا می‌زنند
    @property
    def severity_sum(self):
        return self.residual_score

    @property
    def zone(self):
        return self._zone_of(self.residual_score)

    @property
    def category_color(self):
        return self.CATEGORY_COLOR.get(self.category, "#5a6474")

    @property
    def traced_swot_origins(self):
        """ردیابی خودکار منشأ (فقط نمایشی، بدون رابطه‌ی دیتابیسی جدید): از موارد SWOT
        (تهدید/ضعف) که دستی به این ریسک وصل کردید، تا منبع اصلی هرکدوم (PESTEL/Porter/
        ذینفع/McKinsey 7S/زنجیره ارزش/سناریو)."""
        origins = []
        for si in self.related_swot_items.all():
            source_type, source_detail = si.source_full_detail
            if not source_type:
                continue
            origins.append({"swot_item": si, "source_type": source_type, "source_detail": source_detail})
        return origins

    @property
    def mitigation_list(self):
        return [m.strip() for m in self.mitigation.splitlines() if m.strip()]

    @property
    def consequence_list(self):
        return [c.strip() for c in self.consequence.splitlines() if c.strip()]

    @property
    def sev_class(self):
        return {"crit": "high", "high": "high", "med": "med", "low": "low"}[self.zone]


class SWOTItem(models.Model):
    CATEGORY_CHOICES = [
        ("s", "نقطه قوت"),
        ("w", "نقطه ضعف"),
        ("o", "فرصت"),
        ("t", "تهدید"),
    ]
    IMPACT_CHOICES = [("high", "بالا"), ("med", "متوسط")]
    WEIGHT_CHOICES = [(1, "۱"), (2, "۲"), (3, "۳"), (4, "۴"), (5, "۵")]

    category = models.CharField(max_length=1, choices=CATEGORY_CHOICES)
    text = models.CharField(max_length=300, verbose_name="متن")
    impact = models.CharField(max_length=10, choices=IMPACT_CHOICES, default="med", verbose_name="اهمیت")
    weight = models.PositiveSmallIntegerField(choices=WEIGHT_CHOICES, default=3, verbose_name="وزن اهمیت (۱ تا ۵)")
    # ردیابی منشأ — فرصت/تهدید معمولاً از PESTEL یا پورتر می‌آید؛ قوت/ضعف از 7S یا زنجیره ارزش
    source_pestel = models.ForeignKey(
        "PestelFactor", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="swot_items", verbose_name="عامل محیطی مرتبط (PESTEL)",
    )
    source_porter = models.ForeignKey(
        "PorterForce", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="swot_items", verbose_name="نیروی پورتر مرتبط",
    )
    source_7s = models.ForeignKey(
        "McKinsey7S", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="swot_items", verbose_name="مؤلفه McKinsey 7S مرتبط",
    )
    source_value_chain = models.ForeignKey(
        "ValueChainActivity", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="swot_items", verbose_name="فعالیت زنجیره ارزش مرتبط",
    )
    source_stakeholder = models.ForeignKey(
        "Stakeholder", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="swot_items", verbose_name="ذینفع مرتبط",
    )
    source_scenario = models.ForeignKey(
        "Scenario", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="swot_items", verbose_name="سناریوی مرتبط",
    )
    business_unit = models.ForeignKey(
        "BusinessUnit", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="swot_items", verbose_name="کسب‌وکار",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-weight", "created_at"]
        verbose_name = "مورد SWOT"
        verbose_name_plural = "موارد SWOT"

    def __str__(self):
        return self.text

    @property
    def source(self):
        """اولین منبع تعریف‌شده (اگر باشد) را برمی‌گرداند."""
        return (
            self.source_pestel or self.source_porter or self.source_stakeholder
            or self.source_scenario or self.source_7s or self.source_value_chain
        )

    @property
    def source_label(self):
        """نام ماژول منبع + متن آن را برمی‌گرداند تا نوع منبع همیشه مشخص باشد."""
        if self.source_pestel:
            return f"PESTEL: {self.source_pestel.text}"
        if self.source_porter:
            return f"پورتر: {self.source_porter.get_force_display()}"
        if self.source_stakeholder:
            return f"ذی‌نفع: {self.source_stakeholder.name}"
        if self.source_scenario:
            return f"سناریو: {self.source_scenario.display_title}"
        if self.source_7s:
            return f"McKinsey 7S: {self.source_7s.get_component_display()}"
        if self.source_value_chain:
            return f"زنجیره ارزش: {self.source_value_chain.get_activity_display()}"
        return ""

    @property
    def source_label_full(self):
        """متن کامل و آماده برای هاور — دقیقاً فرمت «نوع: جزئیات کامل» طبق الگوی استاندارد سامانه."""
        source_type, source_detail = self.source_full_detail
        if not source_type:
            return ""
        return f"{source_type}: {source_detail}"

    @property
    def source_full_detail(self):
        """جزئیات کامل منبع (نه فقط عنوان کوتاه) برای ردیابی خودکار — (نوع، متن تفصیلی)."""
        f = self.source_pestel
        if f:
            extra = []
            if f.effect_type:
                extra.append(f"نوع اثر: {f.get_effect_type_display()}")
            if f.related_standard:
                extra.append(f"استاندارد: {f.related_standard}")
            extra_txt = (" — " + " — ".join(extra)) if extra else ""
            return ("PESTEL", f"{f.letter} ({f.get_category_display()}) — {f.text}{extra_txt}")
        f = self.source_porter
        if f:
            extra = f" — نوع اثر: {f.get_effect_type_display()}" if f.effect_type else ""
            return ("Porter", f"{f.get_force_display()} — {f.text}{extra}")
        f = self.source_stakeholder
        if f:
            return ("ذی‌نفع", f"{f.name} — واحد: {f.department or '—'} — نیاز/انتظار: {f.need or '—'}")
        f = self.source_scenario
        if f:
            return ("سناریو", f.display_title)
        f = self.source_7s
        if f:
            return ("McKinsey 7S", f.get_component_display())
        f = self.source_value_chain
        if f:
            return ("زنجیره ارزش", f.get_activity_display())
        return ("", "")


class TOWSStrategy(models.Model):
    CATEGORY_CHOICES = [
        ("so", "SO — تهاجمی"),
        ("st", "ST — تنوع"),
        ("wo", "WO — بازنگری"),
        ("wt", "WT — تدافعی"),
    ]

    category = models.CharField(max_length=2, choices=CATEGORY_CHOICES, verbose_name="نوع راهبرد")
    text = models.TextField(verbose_name="متن راهبرد")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    source_items = models.ManyToManyField(
        "SWOTItem", blank=True, related_name="tows_strategies", verbose_name="موارد SWOT مبنا",
    )
    business_unit = models.ForeignKey(
        "BusinessUnit", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="tows_strategies", verbose_name="کسب‌وکار",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["category", "order"]
        verbose_name = "راهبرد TOWS"
        verbose_name_plural = "راهبردهای TOWS"

    def __str__(self):
        return f"{self.get_category_display()} — {self.text}"


class BusinessUnit(models.Model):
    ARCHETYPE_CHOICES = [
        ("intimacy", "صمیمیت با مشتری"),
        ("excellence", "برتری عملیاتی"),
        ("exclusive", "ایجاد فضای انحصاری"),
        ("other", "سایر"),
    ]

    name = models.CharField(max_length=150, verbose_name="نام کسب‌وکار")
    archetype = models.CharField(max_length=20, choices=ARCHETYPE_CHOICES, default="other", verbose_name="رویکرد استراتژیک")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "کسب‌وکار"
        verbose_name_plural = "کسب‌وکارها"

    def __str__(self):
        return self.name


class StrategyTheme(models.Model):
    """محور استراتژیک — ستون‌های نقشه، مخصوص هر کسب‌وکار (نه یک لیست ثابت سراسری)."""
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.CASCADE, related_name="themes", verbose_name="کسب‌وکار",
    )
    name = models.CharField(max_length=100, verbose_name="نام محور")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")

    class Meta:
        ordering = ["business_unit", "order"]
        verbose_name = "محور نقشه استراتژیک"
        verbose_name_plural = "محورهای نقشه استراتژیک"

    def __str__(self):
        return f"{self.business_unit.name} — {self.name}"


class StrategicObjective(models.Model):
    PERSPECTIVE_CHOICES = [
        ("financial", "مالی"),
        ("customer", "مشتری"),
        ("process", "فرآیندهای داخلی"),
        ("learning", "یادگیری و رشد"),
    ]
    STATUS_CHOICES = [
        ("on", "در مسیر هدف"),
        ("watch", "نیازمند پیگیری"),
        ("risk", "در معرض ریسک"),
    ]

    code = models.CharField(max_length=10, verbose_name="کد (مثل F1، C2)")
    perspective = models.CharField(max_length=20, choices=PERSPECTIVE_CHOICES, verbose_name="منظر BSC")
    theme = models.ForeignKey(
        StrategyTheme, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="objectives", verbose_name="محور استراتژیک",
    )
    title = models.CharField(max_length=300, verbose_name="عنوان هدف")
    kpi = models.CharField(max_length=300, verbose_name="KPI", blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="on", verbose_name="وضعیت")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    feeds_into = models.ManyToManyField(
        "self", blank=True, symmetrical=False, related_name="fed_by",
        verbose_name="این هدف به کدام هدف(ها) کمک می‌کند",
    )
    source_tows = models.ForeignKey(
        "TOWSStrategy", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="objectives", verbose_name="راهبرد TOWS مبنا",
    )
    linked_kpis = models.ManyToManyField(
        "CompanyKPI", blank=True, through="ObjectiveKPIWeight",
        related_name="strategic_objectives", verbose_name="شاخص‌های استراتژیک مرتبط",
    )
    linked_operational_kpis = models.ManyToManyField(
        "OperationalKPI", blank=True, through="ObjectiveOperationalKPIWeight",
        related_name="strategic_objectives", verbose_name="شاخص‌های عملیاتی مرتبط",
    )
    business_unit = models.ForeignKey(
        BusinessUnit, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="objectives", verbose_name="کسب‌وکار",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["order", "code"]
        verbose_name = "هدف استراتژیک"
        verbose_name_plural = "اهداف استراتژیک (نقشه استراتژیک)"

    def __str__(self):
        return f"{self.code} — {self.title}"


class ObjectiveKPIWeight(models.Model):
    """وزن هر شاخص کلان (CompanyKPI) در محاسبه‌ی وضعیت یک کارت هدف استراتژیک به‌خصوص.
    یک شاخص می‌تواند در کارت‌های مختلف وزن‌های متفاوتی داشته باشد."""
    objective = models.ForeignKey(StrategicObjective, on_delete=models.CASCADE)
    kpi = models.ForeignKey("CompanyKPI", on_delete=models.CASCADE)
    weight = models.PositiveIntegerField(default=100, verbose_name="وزن شاخص در این کارت (۱ تا ۱۰۰)")

    class Meta:
        unique_together = ("objective", "kpi")
        verbose_name = "وزن شاخص کلان در کارت هدف"
        verbose_name_plural = "وزن شاخص‌های کلان در کارت‌های هدف"


class ObjectiveOperationalKPIWeight(models.Model):
    """وزن هر شاخص عملیاتی (OperationalKPI) در محاسبه‌ی وضعیت یک کارت هدف استراتژیک به‌خصوص."""
    objective = models.ForeignKey(StrategicObjective, on_delete=models.CASCADE)
    kpi = models.ForeignKey("OperationalKPI", on_delete=models.CASCADE)
    weight = models.PositiveIntegerField(default=100, verbose_name="وزن شاخص در این کارت (۱ تا ۱۰۰)")

    class Meta:
        unique_together = ("objective", "kpi")
        verbose_name = "وزن شاخص عملیاتی در کارت هدف"
        verbose_name_plural = "وزن شاخص‌های عملیاتی در کارت‌های هدف"


class Competitor(models.Model):
    name = models.CharField(max_length=200, verbose_name="نام بازیگر")
    market_share = models.PositiveSmallIntegerField(default=0, verbose_name="سهم بازار (٪)")
    strengths = models.TextField(blank=True, verbose_name="نقاط قوت (هر خط یک مورد)")
    weaknesses = models.TextField(blank=True, verbose_name="نقاط ضعف (هر خط یک مورد)")
    recent_move = models.CharField(max_length=300, blank=True, verbose_name="آخرین حرکت")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["order", "-market_share"]
        verbose_name = "بازیگر بازار"
        verbose_name_plural = "هوش رقابتی و بازار"

    def __str__(self):
        return self.name

    @property
    def strengths_list(self):
        return [s.strip() for s in self.strengths.splitlines() if s.strip()]

    @property
    def weaknesses_list(self):
        return [s.strip() for s in self.weaknesses.splitlines() if s.strip()]


class PestelFactor(models.Model):
    CATEGORY_CHOICES = [
        ("political", "سیاسی"),
        ("economic", "اقتصادی"),
        ("social", "اجتماعی"),
        ("technological", "فناورانه"),
        ("environmental", "زیست‌محیطی"),
        ("legal", "قانونی"),
    ]
    CATEGORY_LETTER = {
        "political": "P", "economic": "E", "social": "S",
        "technological": "T", "environmental": "E", "legal": "L",
    }
    CATEGORY_STYLE = {
        "political": ("var(--primary)", "var(--primary-soft)", "fa-flag"),
        "economic": ("var(--accent)", "var(--accent-soft)", "fa-coins"),
        "social": ("var(--success)", "var(--success-soft)", "fa-users"),
        "technological": ("var(--purple)", "var(--purple-soft)", "fa-microchip"),
        "environmental": ("var(--teal)", "var(--teal-soft)", "fa-leaf"),
        "legal": ("var(--coral)", "var(--coral-soft)", "fa-gavel"),
    }

    KIND_CHOICES = [
        ("factor", "عامل محیطی"),
        ("opportunity", "فرصت"),
        ("threat", "تهدید"),
    ]
    SCALE_CHOICES = [(i, str(i)) for i in range(1, 6)]
    UNCERTAINTY_CHOICES = [("low", "کم"), ("medium", "متوسط"), ("high", "زیاد")]
    HORIZON_CHOICES = [("short", "کوتاه‌مدت"), ("medium", "میان‌مدت"), ("long", "بلندمدت")]
    TREND_CHOICES = [("up", "صعودی"), ("down", "نزولی"), ("flat", "ثابت")]
    UNCERTAINTY_COLOR = {"low": "var(--success)", "medium": "var(--accent)", "high": "#B0413E"}

    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, verbose_name="بُعد")
    kind = models.CharField(max_length=15, choices=KIND_CHOICES, default="factor", verbose_name="نوع")
    text = models.CharField(max_length=500, verbose_name="متن")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    impact_level = models.PositiveSmallIntegerField(choices=SCALE_CHOICES, default=3, verbose_name="میزان اثر")
    probability = models.PositiveSmallIntegerField(choices=SCALE_CHOICES, default=3, verbose_name="احتمال وقوع")
    uncertainty = models.CharField(max_length=10, choices=UNCERTAINTY_CHOICES, default="medium", verbose_name="میزان عدم‌قطعیت")
    horizon = models.CharField(max_length=10, choices=HORIZON_CHOICES, default="medium", verbose_name="افق زمانی")
    trend = models.CharField(max_length=10, choices=TREND_CHOICES, default="flat", verbose_name="روند تغییر")
    created_at = models.DateTimeField(default=timezone.now)

    EFFECT_TYPE_CHOICES = [
        ("opportunity", "فرصت"), ("threat", "تهدید"), ("both", "فرصت/تهدید"),
    ]
    effect_type = models.CharField(max_length=15, choices=EFFECT_TYPE_CHOICES, blank=True, verbose_name="نوع اثر")
    related_standard = models.CharField(max_length=150, blank=True, verbose_name="استاندارد مرتبط")
    detailed_description = models.TextField(blank=True, verbose_name="توضیح تفصیلی (راهنمای درک و امتیازدهی)")
    scoring_guide = models.TextField(blank=True, verbose_name="راهنمای امتیازدهی")
    related_stakeholders = models.ManyToManyField(
        "Stakeholder", blank=True, related_name="linked_pestel_factors", verbose_name="ذینفعان مرتبط",
    )

    class Meta:
        ordering = ["category", "order"]
        verbose_name = "عامل PESTEL"
        verbose_name_plural = "تحلیل PESTEL"

    @property
    def priority_score(self):
        return self.impact_level * self.probability

    @property
    def letter(self):
        return self.CATEGORY_LETTER.get(self.category, "")

    @property
    def uncertainty_color(self):
        return self.UNCERTAINTY_COLOR.get(self.uncertainty, "var(--ink-faint)")

    def __str__(self):
        return f"{self.get_category_display()} — {self.text}"


class PorterForce(models.Model):
    FORCE_CHOICES = [
        ("rivalry", "قدرت رقبای موجود"),
        ("buyer_power", "قدرت چانه‌زنی خریداران"),
        ("supplier_power", "قدرت چانه‌زنی تأمین‌کنندگان"),
        ("new_entrants", "تهدید تازه‌واردان"),
        ("substitutes", "تهدید کالاها/خدمات جایگزین"),
    ]
    FORCE_STYLE = {
        # مرکز (رقبای موجود) رنگ برجسته‌ی خودش را دارد؛ ۴ نیروی بیرونی رنگ‌های متفاوت
        "rivalry": ("#A8321E", "#FBE7E3", "fa-chess-king"),
        "buyer_power": ("#0EA5E9", "#E3F4FC", "fa-user-tag"),
        "supplier_power": ("#8B5CF6", "#EFE9FD", "fa-truck"),
        "new_entrants": ("#EAB308", "#FDF6DD", "fa-door-open"),
        "substitutes": ("#22C55E", "#E4F8EA", "fa-retweet"),
    }
    SCALE_CHOICES = [(i, str(i)) for i in range(1, 6)]
    UNCERTAINTY_CHOICES = [("low", "کم"), ("medium", "متوسط"), ("high", "زیاد")]
    HORIZON_CHOICES = [("short", "کوتاه‌مدت"), ("medium", "میان‌مدت"), ("long", "بلندمدت")]
    TREND_CHOICES = [("up", "صعودی"), ("down", "نزولی"), ("flat", "ثابت")]
    UNCERTAINTY_COLOR = {"low": "var(--success)", "medium": "var(--accent)", "high": "#B0413E"}
    EFFECT_TYPE_CHOICES = [
        ("opportunity", "فرصت"), ("threat", "تهدید"), ("both", "فرصت/تهدید"),
    ]

    force = models.CharField(max_length=20, choices=FORCE_CHOICES, verbose_name="نیروی رقابتی")
    text = models.CharField(max_length=500, verbose_name="متن")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    impact_level = models.PositiveSmallIntegerField(choices=SCALE_CHOICES, default=3, verbose_name="میزان اثر")
    probability = models.PositiveSmallIntegerField(choices=SCALE_CHOICES, default=3, verbose_name="احتمال وقوع")
    uncertainty = models.CharField(max_length=10, choices=UNCERTAINTY_CHOICES, default="medium", verbose_name="میزان عدم‌قطعیت")
    horizon = models.CharField(max_length=10, choices=HORIZON_CHOICES, default="medium", verbose_name="افق زمانی")
    trend = models.CharField(max_length=10, choices=TREND_CHOICES, default="flat", verbose_name="روند تغییر")
    effect_type = models.CharField(max_length=15, choices=EFFECT_TYPE_CHOICES, blank=True, verbose_name="نوع اثر")
    related_standard = models.CharField(max_length=150, blank=True, verbose_name="استاندارد مرتبط")
    detailed_description = models.TextField(blank=True, verbose_name="توضیح تفصیلی (راهنمای درک و امتیازدهی)")
    scoring_guide = models.TextField(blank=True, verbose_name="راهنمای امتیازدهی")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["force", "order"]
        verbose_name = "عامل پورتر"
        verbose_name_plural = "تحلیل پنج نیروی پورتر"

    @property
    def priority_score(self):
        return self.impact_level * self.probability

    @property
    def uncertainty_color(self):
        return self.UNCERTAINTY_COLOR.get(self.uncertainty, "var(--ink-faint)")

    def __str__(self):
        return f"{self.get_force_display()} — {self.text}"

    @property
    def reasons_list(self):
        return [r.strip() for r in self.reasons.splitlines() if r.strip()]

    @property
    def level_color(self):
        return self.LEVEL_COLOR.get(self.level, "var(--ink-faint)")


class OrgIdentity(models.Model):
    """رکورد تکی (singleton) برای چشم‌انداز، مأموریت و امضای مدیریت ارشد."""
    vision = models.TextField(blank=True, verbose_name="چشم‌انداز")
    mission = models.TextField(blank=True, verbose_name="مأموریت")
    management_statement = models.TextField(blank=True, verbose_name="پیام مدیریت ارشد (بالای امضا)")
    signed_by = models.CharField(max_length=150, blank=True, verbose_name="امضاکننده")
    signed_role = models.CharField(max_length=150, blank=True, verbose_name="سمت امضاکننده")
    signed_date = models.CharField(max_length=50, blank=True, verbose_name="تاریخ امضا (شمسی، متن آزاد)")

    class Meta:
        verbose_name = "چشم‌انداز و مأموریت"
        verbose_name_plural = "چشم‌انداز و مأموریت"

    def __str__(self):
        return "چشم‌انداز و مأموریت سازمان"


class OrgValue(models.Model):
    ICON_CHOICES = [
        ("fa-solid fa-trophy", "جام (رقابت/دستاورد)"),
        ("fa-solid fa-handshake", "دست‌دادن (اعتماد/شفافیت)"),
        ("fa-solid fa-shield-halved", "سپر (کرامت/حفاظت از حقوق)"),
        ("fa-solid fa-bullhorn", "بلندگو (اطلاع‌رسانی)"),
        ("fa-solid fa-people-group", "گروه افراد (کارتیمی/کارکنان)"),
        ("fa-solid fa-lightbulb", "لامپ (نوآوری)"),
        ("fa-solid fa-users", "کاربران (وحدت/مشتری)"),
        ("fa-solid fa-heart", "قلب (مشتری‌مداری)"),
        ("fa-solid fa-graduation-cap", "کلاه فارغ‌التحصیلی (آموزش/توسعه)"),
        ("fa-solid fa-compass", "قطب‌نما (جهت‌گیری)"),
        ("fa-solid fa-star", "ستاره (پیش‌فرض)"),
    ]
    COLOR_CHOICES = [
        ("#C97A2B", "کهربایی (نارنجی ملایم)"),
        ("#1E6E7A", "سرمه‌ای فیروزه‌ای"),
        ("#6C56A3", "بنفش ملایم"),
        ("#2E5C8A", "آبی سرمه‌ای"),
        ("#B0413E", "قرمز آجری روشن"),
        ("#D9A441", "طلایی خاکی"),
        ("#3E7A52", "سبز زیتونی"),
        ("#A8321E", "قرمز آجری (مرکز)"),
    ]

    text = models.CharField(max_length=150, verbose_name="ارزش سازمانی")
    is_center = models.BooleanField(default=False, verbose_name="آیا مرکز چرخ است؟")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    icon = models.CharField(max_length=40, blank=True, default="fa-solid fa-star",
                             choices=ICON_CHOICES, verbose_name="آیکون")
    color = models.CharField(max_length=20, blank=True, default="#C97A2B",
                              choices=COLOR_CHOICES, verbose_name="رنگ")
    definition = models.TextField(blank=True, verbose_name="تعریف")
    expected_behaviors = models.TextField(blank=True, verbose_name="رفتارهای مورد انتظار (هر خط یک رفتار)")
    examples = models.TextField(blank=True, verbose_name="نمونه‌های اجرایی در سازمان (هر خط یک نمونه)")
    related_policy = models.ForeignKey(
        "QualityPolicyPoint", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="linked_values", verbose_name="بند خط‌مشی مرتبط",
    )
    related_objectives = models.ManyToManyField(
        "CompanyObjective", blank=True, related_name="linked_org_values", verbose_name="اهداف کلان مرتبط",
    )

    class Meta:
        ordering = ["order"]
        verbose_name = "ارزش سازمانی"
        verbose_name_plural = "ارزش‌های سازمانی"

    def __str__(self):
        return self.text

    @property
    def behaviors_list(self):
        return [b.strip() for b in self.expected_behaviors.splitlines() if b.strip()]

    @property
    def examples_list(self):
        return [e.strip() for e in self.examples.splitlines() if e.strip()]


class QualityPolicyPoint(models.Model):
    number = models.PositiveSmallIntegerField(verbose_name="شماره بند")
    text = models.TextField(verbose_name="متن بند")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")

    class Meta:
        ordering = ["order"]
        verbose_name = "بند خط‌مشی کیفیت"
        verbose_name_plural = "بندهای خط‌مشی کیفیت"

    def __str__(self):
        return f"بند {self.number}"


class McKinsey7S(models.Model):
    COMPONENT_CHOICES = [
        ("strategy", "استراتژی"),
        ("structure", "ساختار"),
        ("systems", "سیستم‌ها"),
        ("shared_values", "ارزش‌های مشترک"),
        ("skills", "مهارت‌ها"),
        ("staff", "کارکنان"),
        ("style", "سبک"),
    ]
    # رنگ، آیکون، نام انگلیسیِ مصوبِ خودِ مدل مکنزی، و گروه (سخت/نرم/مرکز)
    STYLE = {
        "strategy": ("#2E5C8A", "#E3EBF2", "fa-chess-knight", "Strategy", "hard"),
        "structure": ("#1E3F60", "#E3EBF2", "fa-sitemap", "Structure", "hard"),
        "systems": ("#1D7A73", "#DFF0EE", "fa-gears", "Systems", "hard"),
        "shared_values": ("#C97A2B", "#F5E6D3", "fa-star", "Shared Values", "center"),
        "skills": ("#6C56A3", "#ECE8F5", "fa-graduation-cap", "Skills", "soft"),
        "staff": ("#B5583F", "#F7E3DC", "fa-users", "Staff", "soft"),
        "style": ("#3E7A52", "#E1EDE4", "fa-handshake", "Style", "soft"),
    }

    component = models.CharField(max_length=20, choices=COMPONENT_CHOICES, unique=True, verbose_name="مؤلفه")
    status = models.TextField(blank=True, verbose_name="وضعیت فعلی")
    strengths = models.TextField(blank=True, verbose_name="نقاط قوت (هر خط یک مورد)")
    weaknesses = models.TextField(blank=True, verbose_name="نقاط ضعف/ریسک‌ها (هر خط یک مورد)")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "مؤلفه McKinsey 7S"
        verbose_name_plural = "تحلیل McKinsey 7S"

    def __str__(self):
        return self.get_component_display()

    @property
    def strengths_list(self):
        return [s.strip() for s in self.strengths.splitlines() if s.strip()]

    @property
    def weaknesses_list(self):
        return [w.strip() for w in self.weaknesses.splitlines() if w.strip()]


class ValueChainActivity(models.Model):
    """زنجیره ارزش پورتر — ۹ فعالیت ثابت (۵ اصلی + ۴ پشتیبان)."""
    ACTIVITY_CHOICES = [
        ("infra", "زیرساخت‌های شرکت"),
        ("hr", "مدیریت منابع انسانی"),
        ("tech", "توسعه فناوری"),
        ("procurement", "تدارکات"),
        ("inbound", "لجستیک ورودی"),
        ("operations", "عملیات"),
        ("outbound", "لجستیک خروجی"),
        ("marketing", "بازاریابی و فروش"),
        ("service", "خدمات به مشتری"),
    ]
    ACTIVITY_TYPE = {
        "infra": "support", "hr": "support", "tech": "support", "procurement": "support",
        "inbound": "primary", "operations": "primary", "outbound": "primary",
        "marketing": "primary", "service": "primary",
    }

    activity = models.CharField(max_length=20, choices=ACTIVITY_CHOICES, unique=True, verbose_name="فعالیت")
    content = models.TextField(blank=True, verbose_name="اقدامات/محتوا (هر خط یک مورد)")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "فعالیت زنجیره ارزش پورتر"
        verbose_name_plural = "زنجیره ارزش پورتر"

    def __str__(self):
        return self.get_activity_display()

    @property
    def activity_type(self):
        return self.ACTIVITY_TYPE.get(self.activity, "primary")

    @property
    def content_list(self):
        return [c.strip() for c in self.content.splitlines() if c.strip()]


class Stakeholder(models.Model):
    STATUS_CHOICES = [
        ("open", "باز"),
        ("in_progress", "در حال بررسی"),
        ("done", "رسیدگی‌شده"),
    ]
    related_porters = models.ManyToManyField(
        "PorterForce", blank=True, related_name="linked_stakeholders", verbose_name="عوامل Porter مرتبط",
    )

    department = models.CharField(max_length=200, verbose_name="واحد/مدیریت ثبت‌کننده", blank=True)
    name = models.CharField(max_length=200, verbose_name="نام ذینفع")
    is_internal = models.BooleanField(default=False, verbose_name="درون سازمانی")
    is_external = models.BooleanField(default=False, verbose_name="برون سازمانی")
    channel = models.CharField(max_length=300, verbose_name="کانال ارتباطی", blank=True)
    need = models.TextField(verbose_name="نیاز/انتظار ذینفع", blank=True)
    need_flag = models.BooleanField(default=False, verbose_name="نوع: نیاز")
    expectation_flag = models.BooleanField(default=False, verbose_name="نوع: انتظار")
    risk_text = models.TextField(verbose_name="ریسک", blank=True)
    risk_occurrence = models.PositiveIntegerField(null=True, blank=True, verbose_name="احتمال وقوع ریسک")
    risk_severity = models.PositiveIntegerField(null=True, blank=True, verbose_name="شدت ریسک")
    risk_detection = models.PositiveIntegerField(null=True, blank=True, verbose_name="قابلیت تشخیص ریسک")
    risk_score = models.PositiveIntegerField(null=True, blank=True, verbose_name="عدد ریسک")
    opportunity_text = models.TextField(verbose_name="فرصت", blank=True)
    opportunity_importance = models.PositiveIntegerField(null=True, blank=True, verbose_name="امتیاز اهمیت فرصت")
    opportunity_impact = models.PositiveIntegerField(null=True, blank=True, verbose_name="امتیاز تأثیر فرصت")
    opportunity_score = models.PositiveIntegerField(null=True, blank=True, verbose_name="عدد فرصت")
    action = models.TextField(verbose_name="اقدام تعریف‌شده", blank=True)
    related_initiatives = models.ManyToManyField(
        "Initiative", blank=True, related_name="linked_stakeholders", verbose_name="پروژه‌های تحول مرتبط",
    )
    domain = models.CharField(max_length=100, blank=True, verbose_name="حوزه")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="open", verbose_name="وضعیت رسیدگی")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-risk_score"]
        verbose_name = "ذینفع"
        verbose_name_plural = "مخزن ذینفعان"

    def __str__(self):
        return f"{self.name} — {self.need[:40]}"


class CrossImpactFactor(models.Model):
    """نتیجه‌ی نهایی تحلیل اثرات متقابل — جای‌گذاری عوامل کلیدی در ۴ ناحیه (روش MICMAC)."""
    QUADRANT_CHOICES = [
        ("driver", "پیشران‌ها (متغیرهای مستقل)"),
        ("relay", "دوجانبه (سیاست‌گذاری)"),
        ("watch", "خنثی (خودمتصل)"),
        ("resultant", "رصد و دیده‌بانی (وابسته)"),
    ]
    QUADRANT_COLOR = {
        "driver": "#B0413E", "relay": "#C97A2B", "watch": "#5a6474", "resultant": "#2E5C8A",
    }

    text = models.CharField(max_length=200, verbose_name="عامل")
    quadrant = models.CharField(max_length=12, choices=QUADRANT_CHOICES, verbose_name="ناحیه")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    linked_pestel = models.ForeignKey(
        "PestelFactor", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="cross_impact_factors", verbose_name="عامل PESTEL مرتبط (اختیاری)",
    )
    linked_porter = models.ForeignKey(
        "PorterForce", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="cross_impact_factors", verbose_name="نیروی پورتر مرتبط (اختیاری)",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["quadrant", "order"]
        verbose_name = "عامل اثرات متقابل"
        verbose_name_plural = "تحلیل اثرات متقابل"

    def __str__(self):
        return self.text

    @property
    def quadrant_color(self):
        return self.QUADRANT_COLOR.get(self.quadrant, "var(--ink-faint)")


class CrossImpactLink(models.Model):
    """امتیاز اثرگذاری مستقیم یک عامل بر عامل دیگر — پایه‌ی محاسبه‌ی روش MICMAC."""
    SCORE_CHOICES = [(0, "بدون اثر"), (1, "کم"), (2, "متوسط"), (3, "زیاد")]

    from_factor = models.ForeignKey(CrossImpactFactor, related_name="outgoing_links", on_delete=models.CASCADE)
    to_factor = models.ForeignKey(CrossImpactFactor, related_name="incoming_links", on_delete=models.CASCADE)
    score = models.PositiveSmallIntegerField(choices=SCORE_CHOICES, default=0, verbose_name="میزان اثر")

    class Meta:
        unique_together = ("from_factor", "to_factor")
        verbose_name = "اثر مستقیم"
        verbose_name_plural = "ماتریس اثرات مستقیم"

    def __str__(self):
        return f"{self.from_factor} ← {self.to_factor}: {self.score}"


class ScenarioResponseStrategy(models.Model):
    """راهبردهای پاسخ/تاب‌آوری سازمان در چارچوب یک سناریوی مشخص — هر راهبرد به یک سناریو
    وصل است، پس هر سناریو مستقل از بقیه، راهبردهای خودش را (هروقت نوشته شدند) نشان می‌دهد."""
    scenario = models.ForeignKey(
        "Scenario", on_delete=models.CASCADE, related_name="response_strategies", verbose_name="سناریو",
    )
    text = models.TextField(verbose_name="متن راهبرد")
    related_standard = models.CharField(max_length=100, blank=True, verbose_name="استاندارد مرتبط (اختیاری)")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")

    class Meta:
        ordering = ["order"]
        verbose_name = "راهبرد پاسخ به سناریو"
        verbose_name_plural = "راهبردهای پاسخ به سناریو"

    def __str__(self):
        return f"{self.scenario} — {self.text[:40]}"


class ScenarioHighlight(models.Model):
    """تکه‌متن‌هایی از روایت سناریو که دستی (توسط کاربر) به یه عامل ماتریس اثر متقابل
    برچسب‌گذاری شدن — جایگزین تشخیص خودکار قبلی، چون دقت صددرصد و کنترل کامل می‌ده."""
    scenario = models.ForeignKey("Scenario", on_delete=models.CASCADE, related_name="highlights")
    cross_impact_factor = models.ForeignKey(
        "CrossImpactFactor", on_delete=models.CASCADE, related_name="scenario_highlights",
        verbose_name="عامل ماتریس اثر متقابل",
    )
    phrase = models.CharField(max_length=300, verbose_name="تکه‌متن انتخاب‌شده")
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order"]
        verbose_name = "برچسب متن سناریو"
        verbose_name_plural = "برچسب‌های متن سناریو"

    def __str__(self):
        return f"{self.scenario} — «{self.phrase[:30]}» → {self.cross_impact_factor.text}"


class ScenarioAxes(models.Model):
    """رکورد تکی (singleton) برای نام دو محور عدم‌قطعیت سناریوها."""
    axis1_name = models.CharField(max_length=200, default="امکان تأمین منابع مالی", verbose_name="عنوان محور عمودی")
    axis1_positive = models.CharField(max_length=150, default="دستیابی به منابع مالی", verbose_name="قطب مثبت محور عمودی")
    axis1_negative = models.CharField(max_length=150, default="عدم دستیابی به منابع مالی", verbose_name="قطب منفی محور عمودی")
    axis1_source = models.ForeignKey(
        "CrossImpactFactor", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="پیشران مبنای محور عمودی (ماتریس اثر متقابل)",
    )
    axis2_name = models.CharField(max_length=200, default="وضعیت بین‌المللی", verbose_name="عنوان محور افقی")
    axis2_positive = models.CharField(max_length=150, default="تعاملات هدفمند بین‌المللی", verbose_name="قطب مثبت محور افقی")
    axis2_negative = models.CharField(max_length=150, default="تشدید محدودیت‌های بین‌المللی", verbose_name="قطب منفی محور افقی")
    axis2_source = models.ForeignKey(
        "CrossImpactFactor", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="پیشران مبنای محور افقی (ماتریس اثر متقابل)",
    )

    class Meta:
        verbose_name = "محورهای سناریو"
        verbose_name_plural = "محورهای سناریو"

    def __str__(self):
        return "محورهای سناریوسازی"


class Scenario(models.Model):
    """۴ سناریوی ثابت — تقاطع دو محور عدم‌قطعیت (روش سناریونویسی)."""
    QUADRANT_CHOICES = [
        ("prosperity", "پیش به سوی بالندگی"),
        ("exploration", "کنکاش محیطی"),
        ("rocky", "گذر از سنگلاخ"),
        ("foggy", "هوای مه‌آلود"),
    ]
    QUADRANT_COLOR = {
        "prosperity": "#3E7A52", "exploration": "#C97A2B", "rocky": "#2E5C8A", "foggy": "#5a6474",
    }

    quadrant = models.CharField(max_length=15, choices=QUADRANT_CHOICES, unique=True, verbose_name="ناحیه")
    title = models.CharField(max_length=150, blank=True, verbose_name="عنوان سناریو")
    narrative = models.TextField(blank=True, verbose_name="روایت کامل سناریو")
    is_selected = models.BooleanField(default=False, verbose_name="سناریوی منتخب/مبنا")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["quadrant"]
        verbose_name = "سناریو"
        verbose_name_plural = "سناریوهای راهبردی"

    def __str__(self):
        return self.title or self.get_quadrant_display()

    @property
    def manual_highlighted_narrative(self):
        """نسخه‌ی برجسته‌شده‌ی روایت، بر پایه‌ی برچسب‌های دستی کاربر (نه تشخیص خودکار) —
        هر تکه‌متن که کاربر انتخاب و به یه عامل ماتریس وصل کرده، رنگی نشون داده می‌شه؛
        قرمز برای پیشران‌ها، رنگ خودِ ناحیه برای بقیه."""
        text = self.narrative or ""
        if not text:
            return ""
        spans = []
        for h in self.highlights.select_related("cross_impact_factor__linked_pestel", "cross_impact_factor__linked_porter"):
            if not h.phrase:
                continue
            idx = text.find(h.phrase)
            if idx == -1:
                continue
            spans.append((idx, idx + len(h.phrase), h))
        spans.sort(key=lambda s: s[0])
        selected = []
        for s, e, h in spans:
            if any(not (e <= ss or s >= ee) for ss, ee, _ in selected):
                continue
            selected.append((s, e, h))

        out, pos = [], 0
        for s, e, h in selected:
            out.append(escape(text[pos:s]))
            f = h.cross_impact_factor
            color = f.QUADRANT_COLOR.get(f.quadrant, "#5a6474")
            detail_parts = [f"ماتریس اثر متقابل ({f.get_quadrant_display()}): {f.text}"]
            if f.linked_pestel:
                detail_parts.append(f"← منبع (PESTEL): {f.linked_pestel.letter} ({f.linked_pestel.get_category_display()}) — {f.linked_pestel.text}")
            if f.linked_porter:
                detail_parts.append(f"← منبع (Porter): {f.linked_porter.get_force_display()} — {f.linked_porter.text}")
            detail = "&#10;".join(escape(p) for p in detail_parts)
            out.append(f'<span class="manual-highlight" style="color:{color};border-bottom-color:{color};" title="{detail}">{escape(text[s:e])}</span>')
            pos = e
        out.append(escape(text[pos:]))
        return mark_safe("".join(out))

    @property
    def display_title(self):
        return self.title or self.get_quadrant_display()

    @property
    def quadrant_color(self):
        return self.QUADRANT_COLOR.get(self.quadrant, "var(--ink-faint)")


class CompanyObjective(models.Model):
    """اهداف کلان سطح کل شرکت سایپا یدک — مرتبط با اهداف استراتژیک گروه سایپا (شرکت مادر)."""
    code = models.CharField(max_length=10, unique=True, verbose_name="کد هدف")
    group_title = models.CharField(max_length=300, blank=True, verbose_name="هدف کلان استراتژیک گروه")
    title = models.CharField(max_length=300, verbose_name="عنوان هدف")
    description = models.TextField(blank=True, verbose_name="تشریح هدف")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["order"]
        verbose_name = "هدف کلان شرکت"
        verbose_name_plural = "اهداف کلان شرکت"

    def __str__(self):
        return f"{self.code} — {self.title}"


class CompanyKPI(models.Model):
    """شاخص‌های کلیدی عملکرد سطح کل شرکت — وصل به اهداف کلان شرکت."""
    DOMAIN_CHOICES = [
        ("Q", "کیفیت (Quality)"),
        ("D", "تحویل/حجم (Delivery)"),
        ("C", "هزینه/درآمد (Cost)"),
        ("M", "مدیریتی (Management)"),
    ]
    DOMAIN_COLOR = {"Q": "#2E5C8A", "D": "#C97A2B", "C": "#3E7A52", "M": "#5a6474"}

    code = models.CharField(max_length=10, unique=True, verbose_name="کد شاخص")
    domain = models.CharField(max_length=1, choices=DOMAIN_CHOICES, default="Q", verbose_name="حوزه اثربخشی")
    name = models.CharField(max_length=300, verbose_name="شاخص کلیدی")
    source_operational_kpi = models.ForeignKey(
        "OperationalKPI", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="promoted_to_company_kpis", verbose_name="برگرفته از شاخص عملیاتی (اختیاری)",
    )
    unit = models.CharField(max_length=60, blank=True, verbose_name="واحد سنجش")
    target_1404 = models.CharField(max_length=60, blank=True, verbose_name="هدف سال ۱۴۰۴")
    actual_1404 = models.CharField(max_length=60, blank=True, verbose_name="عملکرد ۱۴۰۴")
    target_1405 = models.CharField(max_length=60, blank=True, verbose_name="هدف سال ۱۴۰۵")
    actual_1405 = models.CharField(max_length=60, blank=True, verbose_name="عملکرد ۱۴۰۵")
    progress_1405 = models.CharField(max_length=20, blank=True, verbose_name="درصد تحقق (دستی)")
    objectives = models.ManyToManyField(
        CompanyObjective, blank=True, related_name="kpis", verbose_name="اهداف مرتبط",
    )
    is_monitoring = models.BooleanField(default=False, verbose_name="صرفاً پایشی (بدون هدف مستقیم)")
    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["order"]
        verbose_name = "شاخص کلان شرکت"
        verbose_name_plural = "شاخص‌های کلان شرکت"

    def __str__(self):
        return f"{self.code} — {self.name}"

    @property
    def domain_color(self):
        return self.DOMAIN_COLOR.get(self.domain, "var(--ink-faint)")

    @property
    def progress_pct(self):
        """درصد پیشرفت نسبت هدف ۱۴۰۴ به عملکرد، فقط اگر هردو عددی باشند."""
        try:
            t = float(self.target_1404)
            a = float(self.actual_1404)
            if t == 0:
                return None
            pct = round(a / t * 100)
            return max(0, min(pct, 150))
        except (TypeError, ValueError):
            return None

    @property
    def progress_pct_1405(self):
        """درصد تحقق هدف ۱۴۰۵ نسبت به عملکرد ۱۴۰۵، فقط اگر هردو عددی باشند."""
        try:
            t = float(self.target_1405)
            a = float(self.actual_1405)
            if t == 0:
                return None
            pct = round(a / t * 100)
            return max(0, min(pct, 150))
        except (TypeError, ValueError):
            return None

    @property
    def manual_progress_value(self):
        """عدد درصد را از فیلد آزاد «درصد تحقق» (مثلاً «۸۵٪» یا «85%») استخراج می‌کند."""
        import re
        if not self.progress_1405:
            return None
        text = self.progress_1405
        persian_digits = "۰۱۲۳۴۵۶۷۸۹"
        for i, d in enumerate(persian_digits):
            text = text.replace(d, str(i))
        m = re.search(r"\d+(\.\d+)?", text)
        if not m:
            return None
        try:
            return round(float(m.group()))
        except ValueError:
            return None

    @property
    def progress_color(self):
        p = self.progress_pct
        if p is None:
            return "#9aa3ac"
        if p >= 90:
            return "#3E7A52"
        if p >= 80:
            return "#C97A2B"
        return "#B0413E"


class RawIdentifiedFactor(models.Model):
    """آرشیو ۵۲۵ عاملی که در ابتدای کار توسط معاونت‌های مختلف سازمان شناسایی و جمع‌آوری
    شدند — قبل از هرگونه پالایش/امتیازدهی. صرفاً مرجع تاریخی است، نه بخشی از فرآیند فعلی."""
    SOURCE_CHOICES = [("pestel", "PESTEL"), ("porter", "Porter")]

    source_type = models.CharField(max_length=10, choices=SOURCE_CHOICES, verbose_name="نوع")
    department = models.CharField(max_length=150, blank=True, verbose_name="معاونت/واحد پیشنهاددهنده")
    category = models.CharField(max_length=150, blank=True, verbose_name="دسته‌بندی")
    text = models.TextField(verbose_name="شرح عامل")
    row_number = models.PositiveIntegerField(default=0, verbose_name="ردیف اصلی در فایل مرجع")

    class Meta:
        ordering = ["source_type", "row_number"]
        verbose_name = "عامل شناسایی‌شده اولیه (آرشیو)"
        verbose_name_plural = "آرشیو عوامل شناسایی‌شده اولیه"

    def __str__(self):
        return f"{self.get_source_type_display()} — {self.text[:40]}"


class OperationalKPI(models.Model):
    """بانک شاخص‌های عملیاتی/دپارتمانی کل سازمان — سطح جدا و پایین‌تر از «شاخص‌های کلان
    شرکت» (CompanyKPI)، طبق استاندارد Cascading در BSC. مرجع، نه لزوماً همه‌شان پایش‌شونده."""
    DOMAIN_CHOICES = [
        ("Q", "کیفیت (Quality)"),
        ("D", "تحویل/حجم (Delivery)"),
        ("C", "هزینه/درآمد (Cost)"),
        ("M", "مدیریتی (Management)"),
    ]
    DOMAIN_COLOR = {"Q": "#2E5C8A", "D": "#C97A2B", "C": "#3E7A52", "M": "#5a6474"}

    code = models.CharField(max_length=20, unique=True, verbose_name="کد شاخص")
    title = models.CharField(max_length=300, verbose_name="عنوان شاخص")
    domain = models.CharField(max_length=1, choices=DOMAIN_CHOICES, default="Q", verbose_name="حوزه اثربخشی")
    unit = models.CharField(max_length=60, blank=True, verbose_name="واحد سنجش")
    department = models.CharField(max_length=150, blank=True, verbose_name="دپارتمان مالک")
    target_1404 = models.CharField(max_length=60, blank=True, verbose_name="هدف سال ۱۴۰۴ (تجمعی)")
    actual_1404 = models.CharField(max_length=60, blank=True, verbose_name="عملکرد ۱۴۰۴ (تجمعی)")
    target_month = models.CharField(max_length=60, blank=True, verbose_name="هدف ماه جاری")
    actual_month = models.CharField(max_length=60, blank=True, verbose_name="عملکرد ماه جاری")
    progress_month = models.CharField(max_length=20, blank=True, verbose_name="درصد تحقق ماه جاری (دستی)")
    target_1405 = models.CharField(max_length=60, blank=True, verbose_name="هدف سال ۱۴۰۵ (تجمعی)")
    actual_1405 = models.CharField(max_length=60, blank=True, verbose_name="عملکرد ۱۴۰۵ (تجمعی)")
    progress_1405 = models.CharField(max_length=20, blank=True, verbose_name="درصد تحقق (دستی)")
    is_confidential = models.BooleanField(default=False, verbose_name="محرمانه (هدف/عملکرد سالانه برای کاربر مهمان مخفی شود)")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")

    class Meta:
        ordering = ["department", "order", "code"]
        verbose_name = "شاخص عملیاتی"
        verbose_name_plural = "شاخص‌های عملیاتی"

    def __str__(self):
        return f"{self.code} — {self.title}"

    @property
    def progress_pct(self):
        try:
            t = float(self.target_1404)
            a = float(self.actual_1404)
            if t == 0:
                return None
            return max(0, min(round(a / t * 100), 150))
        except (TypeError, ValueError):
            return None

    @property
    def progress_pct_1405(self):
        try:
            t = float(self.target_1405)
            a = float(self.actual_1405)
            if t == 0:
                return None
            return max(0, min(round(a / t * 100), 150))
        except (TypeError, ValueError):
            return None

    @property
    def manual_progress_value(self):
        import re
        if not self.progress_1405:
            return None
        text = self.progress_1405
        persian_digits = "۰۱۲۳۴۵۶۷۸۹"
        for i, d in enumerate(persian_digits):
            text = text.replace(d, str(i))
        m = re.search(r"\d+(\.\d+)?", text)
        if not m:
            return None
        try:
            return round(float(m.group()))
        except ValueError:
            return None

    @property
    def progress_color(self):
        p = self.manual_progress_value
        if p is None:
            return "#9aa3ac"
        if p >= 90:
            return "#3E7A52"
        if p >= 80:
            return "#C97A2B"
        return "#B0413E"

    @property
    def month_progress_pct(self):
        """درصد پیشرفت هدف/عملکرد ماه جاری، فقط اگر هردو مقدار عددی باشند."""
        try:
            t = float(self.target_month)
            a = float(self.actual_month)
            if t == 0:
                return None
            pct = round(a / t * 100)
            return max(0, min(pct, 150))
        except (TypeError, ValueError):
            return None

    @property
    def month_progress_color(self):
        p = self.month_progress_pct
        if p is None:
            return "#9aa3ac"
        if p >= 90:
            return "#3E7A52"
        if p >= 80:
            return "#C97A2B"
        return "#B0413E"

    @property
    def manual_progress_month_value(self):
        """درصد تحقق ماه جاری که کاربر به‌صورت دستی وارد کرده (مثل manual_progress_value
        برای سال، ولی مخصوص ماه جاری)."""
        import re
        if not self.progress_month:
            return None
        text = self.progress_month
        persian_digits = "۰۱۲۳۴۵۶۷۸۹"
        for i, d in enumerate(persian_digits):
            text = text.replace(d, str(i))
        m = re.search(r"\d+(\.\d+)?", text)
        if not m:
            return None
        try:
            return round(float(m.group()))
        except ValueError:
            return None

    @property
    def progress_month_color(self):
        p = self.manual_progress_month_value
        if p is None:
            return "#9aa3ac"
        if p >= 90:
            return "#3E7A52"
        if p >= 80:
            return "#C97A2B"
        return "#B0413E"

    @property
    def domain_color(self):
        return self.DOMAIN_COLOR.get(self.domain, "var(--ink-faint)")


def _parse_persian_number(text):
    """رشته‌ی عددی (احتمالاً با ارقام فارسی/جداکننده هزارگان) را به float تبدیل می‌کند؛
    اگر عدد معتبری داخلش نبود None برمی‌گرداند. برای رسم نمودار (نیاز به عدد خالص)."""
    if not text:
        return None
    s = str(text)
    persian_digits = "۰۱۲۳۴۵۶۷۸۹"
    for i, d in enumerate(persian_digits):
        s = s.replace(d, str(i))
    s = s.replace(",", "").replace("٬", "").strip()
    m = re.search(r"-?\d+(\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group())
    except ValueError:
        return None


class OperationalKPITrendPoint(models.Model):
    """داده‌ی روند ماهانه‌ی یک شاخص عملیاتی — کاملاً جدا از هدف/عملکرد ماه جاری یا
    تجمعی سالانه؛ فقط برای رسم «نمودار روند» به‌کار می‌رود. هر رکورد یک ماه از یک
    سال شمسی مشخص برای یک شاخص است (داده‌ها وابسته به سال نگه‌داری می‌شوند)."""
    MONTH_CHOICES = [
        (1, "فروردین"), (2, "اردیبهشت"), (3, "خرداد"), (4, "تیر"),
        (5, "مرداد"), (6, "شهریور"), (7, "مهر"), (8, "آبان"),
        (9, "آذر"), (10, "دی"), (11, "بهمن"), (12, "اسفند"),
    ]

    kpi = models.ForeignKey(
        OperationalKPI, on_delete=models.CASCADE, related_name="trend_points",
        verbose_name="شاخص عملیاتی",
    )
    year = models.CharField(max_length=4, verbose_name="سال (شمسی)")
    month = models.PositiveSmallIntegerField(choices=MONTH_CHOICES, verbose_name="ماه")
    target = models.CharField(max_length=60, blank=True, verbose_name="هدف")
    actual = models.CharField(max_length=60, blank=True, verbose_name="عملکرد")

    class Meta:
        ordering = ["kpi", "year", "month"]
        unique_together = ("kpi", "year", "month")
        verbose_name = "داده روند شاخص عملیاتی"
        verbose_name_plural = "داده‌های روند شاخص‌های عملیاتی"

    def __str__(self):
        return f"{self.kpi.code} — {self.year}/{self.get_month_display()}"

    @property
    def target_value(self):
        return _parse_persian_number(self.target)

    @property
    def actual_value(self):
        return _parse_persian_number(self.actual)


class KPIAnalysisReport(models.Model):
    """گزارش تحلیل عملکرد ماهانه‌ی یک شاخص عملیاتی (فرم «شناسایی و اعلام گزارش تحلیل
    عملکرد شاخص»). برای هر شاخص و هر ماه از یک سال شمسی حداکثر یک گزارش داریم.
    هدف/عملکرد/درصد تحقق عمداً اینجا ذخیره نمی‌شوند — از «اطلاعات روند ماهانه»
    و ردیف خود شاخص خوانده و فقط نمایش داده می‌شوند. هیچ شرط درصدی (مثل زیر ۹۰٪)
    برای ثبت گزارش وجود ندارد."""
    MONTH_CHOICES = OperationalKPITrendPoint.MONTH_CHOICES

    kpi = models.ForeignKey(
        OperationalKPI, on_delete=models.CASCADE, related_name="analysis_reports",
        verbose_name="شاخص عملیاتی",
    )
    year = models.CharField(max_length=4, verbose_name="سال (شمسی)")
    month = models.PositiveSmallIntegerField(choices=MONTH_CHOICES, verbose_name="ماه")
    notes = models.TextField(blank=True, verbose_name="توضیحات")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["kpi", "year", "month"]
        unique_together = ("kpi", "year", "month")
        verbose_name = "گزارش تحلیل عملکرد شاخص"
        verbose_name_plural = "گزارش‌های تحلیل عملکرد شاخص‌ها"

    def __str__(self):
        return f"{self.kpi.code} — {self.year}/{self.get_month_display()}"


class KPIAnalysisRow(models.Model):
    """یک ردیف از جدول فرم تحلیل: دلیل/عارضه، درصد تأثیرگذاری، برنامه بهبود،
    زمان اثرگذاری و (اختیاری) پروژه‌ی مرتبطِ ثبت‌شده در بخش پروژه‌ها."""
    EFFECT_TIME_CHOICES = [
        ("1m", "یک ماه"),
        ("3m", "سه ماه"),
        ("6m", "شش ماه"),
        ("1y", "یک سال"),
        ("ongoing", "مستمر"),
    ]

    report = models.ForeignKey(
        KPIAnalysisReport, on_delete=models.CASCADE, related_name="rows", verbose_name="گزارش",
    )
    cause = models.TextField(blank=True, verbose_name="شرح دلیل / عارضه شناسایی‌شده")
    impact_percent = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="درصد تأثیرگذاری",
    )
    improvement_plan = models.TextField(blank=True, verbose_name="برنامه بهبود")
    effect_time = models.CharField(
        max_length=10, choices=EFFECT_TIME_CHOICES, blank=True, verbose_name="زمان اثرگذاری",
    )
    initiative = models.ForeignKey(
        Initiative, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="kpi_analysis_rows", verbose_name="پروژه/اقدام مرتبط",
    )
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")

    class Meta:
        ordering = ["report", "order", "id"]
        verbose_name = "ردیف گزارش تحلیل شاخص"
        verbose_name_plural = "ردیف‌های گزارش تحلیل شاخص"

    def __str__(self):
        return f"{self.report} — {self.cause[:30]}"


def document_upload_path(instance, filename):
    from django.utils.text import slugify
    import os
    ext = os.path.splitext(filename)[1]
    return f"documents/{instance.category}/{slugify(instance.title) or 'doc'}{ext}"


class ExchangeRate(models.Model):
    """نرخ ارز — ثبت دستی کارشناس."""
    currency_name = models.CharField(max_length=60, verbose_name="نام ارز")
    value_rial = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="نرخ (ریال)")
    period_date = models.DateField(verbose_name="تاریخ نرخ")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    note = models.TextField(blank=True, verbose_name="توضیح (اختیاری)")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-period_date"]
        verbose_name = "نرخ ارز"
        verbose_name_plural = "نرخ‌های ارز"

    def __str__(self):
        return f"{self.currency_name} — {self.period_date}"


class LegalTradeRequirement(models.Model):
    """الزامات قانونی و تجاری (داخلی و بین‌المللی، شامل تحریم‌ها)."""
    TYPE_CHOICES = [("domestic", "داخلی"), ("international", "بین‌المللی / تحریم")]
    IMPACT_CHOICES = [("high", "بالا"), ("medium", "متوسط"), ("low", "پایین")]

    title = models.CharField(max_length=250, verbose_name="عنوان الزام/محدودیت")
    item_type = models.CharField(max_length=15, choices=TYPE_CHOICES, verbose_name="نوع")
    announce_date = models.DateField(null=True, blank=True, verbose_name="تاریخ ابلاغ")
    effective_date = models.DateField(null=True, blank=True, verbose_name="تاریخ اجرا/مهلت")
    organization = models.CharField(max_length=150, blank=True, verbose_name="سازمان مربوطه")
    impact_level = models.CharField(max_length=10, choices=IMPACT_CHOICES, default="medium", verbose_name="سطح اثر بر ما")
    description = models.TextField(blank=True, verbose_name="توضیح اثر")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-effective_date", "-entered_at"]
        verbose_name = "الزام قانونی/تجاری"
        verbose_name_plural = "الزامات قانونی و تجاری"

    def __str__(self):
        return self.title


class VehicleMarketStat(models.Model):
    """آمار تولید/فروش خودرو کشور."""
    period_label = models.CharField(max_length=40, verbose_name="دوره (مثلاً مرداد ۱۴۰۵)")
    total_production = models.PositiveIntegerField(null=True, blank=True, verbose_name="تعداد تولید کل کشور")
    total_sales = models.PositiveIntegerField(null=True, blank=True, verbose_name="تعداد فروش کل کشور")
    brand_breakdown = models.TextField(blank=True, verbose_name="تفکیک برند (اختیاری)")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "آمار بازار خودرو کشور"
        verbose_name_plural = "آمار تولید و فروش خودرو کشور"

    def __str__(self):
        return f"آمار خودرو کشور — {self.period_label}"


class EVTrend(models.Model):
    """روند خودروی برقی/هیبریدی در کشور."""
    period_label = models.CharField(max_length=40, verbose_name="دوره")
    ev_count = models.PositiveIntegerField(null=True, blank=True, verbose_name="تعداد خودروی برقی/هیبریدی ثبت‌شده")
    incentive_policies = models.TextField(blank=True, verbose_name="سیاست‌های تشویقی دولت")
    charging_infrastructure = models.TextField(blank=True, verbose_name="وضعیت زیرساخت شارژ")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "روند خودروی برقی/هیبریدی"
        verbose_name_plural = "روند خودروهای برقی/هیبریدی"

    def __str__(self):
        return f"روند EV — {self.period_label}"


class CustomerSatisfactionBenchmark(models.Model):
    """بنچمارک رضایت مشتری صنعت (برای مقایسه با شاخص‌های داخلی رضایت مشتری)."""
    period_label = models.CharField(max_length=40, verbose_name="دوره")
    industry_avg_satisfaction = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="میانگین رضایت صنعت (٪ یا امتیاز)")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع بنچمارک")
    note = models.TextField(blank=True, verbose_name="توضیح (اختیاری)")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "بنچمارک رضایت مشتری صنعت"
        verbose_name_plural = "بنچمارک‌های رضایت مشتری صنعت"

    def __str__(self):
        return f"بنچمارک رضایت — {self.period_label}"


class SupplierCondition(models.Model):
    """شرایط تأمین‌کنندگان (داخلی و بین‌المللی)."""
    SUPPLIER_TYPE_CHOICES = [("domestic", "داخلی"), ("international", "بین‌المللی")]
    STATUS_CHOICES = [("stable", "باثبات"), ("risky", "پرریسک"), ("sanctioned", "تحریم/محدود")]

    supplier_type = models.CharField(max_length=15, choices=SUPPLIER_TYPE_CHOICES, default="international", verbose_name="نوع تأمین‌کننده")
    country = models.CharField(max_length=80, verbose_name="کشور/منطقه‌ی تأمین‌کننده")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="stable", verbose_name="وضعیت سیاسی/تجاری")
    delivery_time_days = models.PositiveIntegerField(null=True, blank=True, verbose_name="زمان تحویل تخمینی (روز)")
    local_currency_rate = models.CharField(max_length=100, blank=True, verbose_name="نرخ ارز محلی مرتبط (اختیاری)")
    description = models.TextField(blank=True, verbose_name="توضیح")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["supplier_type", "country"]
        verbose_name = "شرایط تأمین‌کننده"
        verbose_name_plural = "شرایط تأمین‌کنندگان"

    def __str__(self):
        return self.country


class InterestInflationRate(models.Model):
    """نرخ سود بانکی و تورم."""
    period_label = models.CharField(max_length=40, verbose_name="دوره")
    inflation_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="نرخ تورم نقطه‌به‌نقطه (٪)")
    bank_interest_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="نرخ سود تسهیلات بانکی (٪)")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "نرخ سود و تورم"
        verbose_name_plural = "نرخ‌های سود بانکی و تورم"

    def __str__(self):
        return f"سود/تورم — {self.period_label}"


class LaborMarketStat(models.Model):
    """بازار کار و دستمزد صنعت."""
    period_label = models.CharField(max_length=40, verbose_name="دوره")
    job_role = models.CharField(max_length=120, verbose_name="رده‌ی شغلی")
    avg_industry_salary = models.DecimalField(max_digits=14, decimal_places=0, null=True, blank=True, verbose_name="میانگین حقوق صنعت (ریال)")
    turnover_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="نرخ ترک شغل صنعت (٪ اختیاری)")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "آمار بازار کار صنعت"
        verbose_name_plural = "آمار بازار کار و دستمزد صنعت"

    def __str__(self):
        return f"{self.job_role} — {self.period_label}"


class DomesticRawMaterial(models.Model):
    """قیمت مواد اولیه‌ی داخلی و نهاده‌های تولید."""
    material_name = models.CharField(max_length=100, verbose_name="نام ماده")
    usage_type = models.CharField(max_length=100, blank=True, verbose_name="نوع کاربرد (اختیاری)")
    price = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="قیمت داخلی (ریال)")
    unit = models.CharField(max_length=30, verbose_name="واحد (کیلوگرم/تن/...)")
    monthly_fluctuation_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="نرخ نوسان ماهانه (٪ اختیاری)")
    period_label = models.CharField(max_length=40, verbose_name="دوره")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["material_name", "-entered_at"]
        verbose_name = "قیمت ماده‌ی اولیه‌ی داخلی"
        verbose_name_plural = "قیمت مواد اولیه‌ی داخلی"

    def __str__(self):
        return f"{self.material_name} — {self.period_label}"


class VehicleLoanRate(models.Model):
    """نرخ تسهیلات خرید خودرو."""
    period_label = models.CharField(max_length=40, verbose_name="دوره")
    interest_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="نرخ سود وام خودرو (٪)")
    max_loan_amount = models.DecimalField(max_digits=16, decimal_places=0, null=True, blank=True, verbose_name="حداکثر مبلغ وام (ریال)")
    mandatory_down_payment_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="پیش‌پرداخت اجباری (٪)")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "نرخ تسهیلات خرید خودرو"
        verbose_name_plural = "نرخ‌های تسهیلات خرید خودرو"

    def __str__(self):
        return f"تسهیلات خودرو — {self.period_label}"


class VehiclePartsTradeStat(models.Model):
    """آمار واردات/صادرات خودرو و قطعات."""
    period_label = models.CharField(max_length=40, verbose_name="دوره")
    imported_vehicle_count = models.PositiveIntegerField(null=True, blank=True, verbose_name="تعداد خودروی وارداتی")
    parts_import_value = models.DecimalField(max_digits=16, decimal_places=0, null=True, blank=True, verbose_name="ارزش واردات قطعات (دلار)")
    parts_export_value = models.DecimalField(max_digits=16, decimal_places=0, null=True, blank=True, verbose_name="ارزش صادرات قطعات (دلار)")
    origin_destination = models.CharField(max_length=150, blank=True, verbose_name="کشور مبدأ/مقصد عمده")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "آمار واردات/صادرات قطعات و خودرو"
        verbose_name_plural = "آمار واردات/صادرات قطعات و خودرو"

    def __str__(self):
        return f"واردات/صادرات — {self.period_label}"


class StrategicElectronicPart(models.Model):
    """وضعیت قطعات راهبردی و الکترونیک (چیپ، ECU و مشابه) — حساس برای خدمات پس از فروش."""
    STATUS_CHOICES = [("normal", "عادی"), ("limited", "محدود"), ("critical", "بحرانی")]

    part_name = models.CharField(max_length=150, verbose_name="نام قطعه")
    global_inventory_note = models.TextField(blank=True, verbose_name="وضعیت موجودی انبار جهانی")
    delivery_time_days = models.PositiveIntegerField(null=True, blank=True, verbose_name="زمان تحویل (روز)")
    price_usd = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, verbose_name="قیمت (دلار)")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="normal", verbose_name="وضعیت")
    source_name = models.CharField(max_length=150, blank=True, verbose_name="منبع")
    analyst_note = models.TextField(blank=True, verbose_name="تحلیل/برداشت کارشناس")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="ثبت‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-entered_at"]
        verbose_name = "وضعیت قطعه‌ی راهبردی/الکترونیک"
        verbose_name_plural = "قطعات راهبردی و الکترونیک"

    def __str__(self):
        return self.part_name


class MarketIntelReport(models.Model):
    """گزارش تحلیلی دوره‌ای هوش بازار — یه روایت واحد که همه‌ی دسته‌های هوش بازار
    (نرخ ارز، الزامات قانونی، رقبا، مواد اولیه و...) رو کنار هم می‌ذاره و تفسیر
    می‌کنه؛ برخلاف رکوردهای دیگه که هرکدوم فقط یه عدد/رویداد تنها هستن."""
    title = models.CharField(max_length=250, verbose_name="عنوان گزارش")
    period_label = models.CharField(max_length=40, verbose_name="دوره (مثلاً مرداد ۱۴۰۵)")
    report_date = models.DateField(verbose_name="تاریخ تهیه‌ی گزارش")
    summary = models.TextField(verbose_name="خلاصه‌ی اجرایی")
    content = models.TextField(verbose_name="متن کامل تحلیل")
    key_risks = models.TextField(blank=True, verbose_name="ریسک‌های کلیدی این دوره (اختیاری)")
    key_opportunities = models.TextField(blank=True, verbose_name="فرصت‌های کلیدی این دوره (اختیاری)")
    recommended_actions = models.TextField(blank=True, verbose_name="اقدامات پیشنهادی (اختیاری)")
    entered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, verbose_name="تهیه‌شده توسط")
    entered_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ["-report_date"]
        verbose_name = "گزارش تحلیلی دوره‌ای"
        verbose_name_plural = "گزارش‌های تحلیلی دوره‌ای"

    def __str__(self):
        return f"{self.title} — {self.period_label}"


class Document(models.Model):
    """اسناد بالادستی و دستورالعمل‌های سازمانی."""
    CATEGORY_CHOICES = [
        ("upstream", "سند بالادستی"),
        ("guideline", "دستورالعمل"),
    ]

    title = models.CharField(max_length=250, verbose_name="عنوان سند")
    code = models.CharField(max_length=60, blank=True, verbose_name="کد دستورالعمل/سند")
    category = models.CharField(max_length=15, choices=CATEGORY_CHOICES, default="upstream", verbose_name="دسته")
    description = models.TextField(blank=True, verbose_name="توضیح کوتاه")
    file = models.FileField(upload_to=document_upload_path, verbose_name="فایل")
    approved_at = models.DateField(null=True, blank=True, verbose_name="تاریخ تصویب")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["category", "order", "-uploaded_at"]
        verbose_name = "سند"
        verbose_name_plural = "اسناد و دستورالعمل‌ها"

    def __str__(self):
        return self.title

    @property
    def file_ext(self):
        import os
        return os.path.splitext(self.file.name)[1].lower().lstrip(".")

    @property
    def file_icon(self):
        return {
            "pdf": "fa-file-pdf", "doc": "fa-file-word", "docx": "fa-file-word",
            "xls": "fa-file-excel", "xlsx": "fa-file-excel",
            "ppt": "fa-file-powerpoint", "pptx": "fa-file-powerpoint",
        }.get(self.file_ext, "fa-file")


class StrategicKPI(models.Model):
    """شاخص کلیدی عملکرد وصل به یک هدف مشخص در نقشه استراتژیک (سطح کسب‌وکار)."""
    STATUS_CHOICES = [
        ("on_track", "در مسیر هدف"),
        ("at_risk", "در معرض ریسک"),
        ("off_track", "خارج از مسیر"),
    ]
    TREND_CHOICES = [("up", "صعودی"), ("down", "نزولی"), ("flat", "پایدار")]
    STATUS_COLOR = {"on_track": "#3E7A52", "at_risk": "#C97A2B", "off_track": "#B0413E"}

    objective = models.ForeignKey(
        StrategicObjective, on_delete=models.CASCADE, related_name="kpis", verbose_name="هدف مرتبط",
    )
    name = models.CharField(max_length=200, verbose_name="نام شاخص")
    unit = models.CharField(max_length=60, blank=True, verbose_name="واحد سنجش")
    target = models.CharField(max_length=60, blank=True, verbose_name="مقدار هدف")
    actual = models.CharField(max_length=60, blank=True, verbose_name="مقدار واقعی")
    trend = models.CharField(max_length=10, choices=TREND_CHOICES, default="flat", verbose_name="روند")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="on_track", verbose_name="وضعیت")
    owner = models.CharField(max_length=150, blank=True, verbose_name="مسئول")
    period = models.CharField(max_length=60, blank=True, verbose_name="دوره پایش")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")

    class Meta:
        ordering = ["order"]
        verbose_name = "شاخص هدف استراتژیک"
        verbose_name_plural = "شاخص‌های اهداف استراتژیک"

    def __str__(self):
        return f"{self.name} ({self.objective.code})"

    @property
    def status_color(self):
        return self.STATUS_COLOR.get(self.status, "var(--ink-faint)")

    @property
    def progress_pct(self):
        try:
            t = float(self.target)
            a = float(self.actual)
            if t == 0:
                return None
            return max(0, min(round(a / t * 100), 150))
        except (TypeError, ValueError):
            return None


class LegalRequirement(models.Model):
    """بانک الزامات قانونی و سازمانی سایپا یدک."""
    related_pestel = models.ForeignKey(
        "PestelFactor", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="linked_legal_requirements", verbose_name="عامل PESTEL مرتبط",
    )
    title = models.CharField(max_length=400, verbose_name="الزامات قانونی و سازمانی")
    source = models.CharField(max_length=200, blank=True, verbose_name="مأخذ الزام")
    is_legal = models.BooleanField(default=False, verbose_name="قانونی")
    is_organizational = models.BooleanField(default=False, verbose_name="سازمانی")
    is_internal = models.BooleanField(default=False, verbose_name="درون سازمانی")
    is_external = models.BooleanField(default=False, verbose_name="برون سازمانی")
    revision_date = models.CharField(max_length=40, blank=True, verbose_name="تاریخ ویرایش الزام")
    related_documents = models.TextField(blank=True, verbose_name="مستندات داخلی مرتبط")
    scope = models.CharField(max_length=300, blank=True, verbose_name="محل کاربرد")
    risk_text = models.TextField(blank=True, verbose_name="ریسک")
    opportunity_text = models.TextField(blank=True, verbose_name="فرصت")
    notes = models.TextField(blank=True, verbose_name="توضیحات")
    department = models.CharField(max_length=200, blank=True, verbose_name="نام مدیریت/معاونت")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["department", "title"]
        verbose_name = "الزام قانونی"
        verbose_name_plural = "بانک الزامات قانونی"

    def __str__(self):
        return self.title


class EnvironmentalFactor(models.Model):
    """بانک شناسایی و امتیازدهی عوامل محیطی تأثیرگذار (ترکیب PESTEL و پنج نیروی پورتر) —
    منبع انتخاب عوامل کلیدی برای ماتریس اثر متقابل."""
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ردیف اصلی")
    category = models.CharField(max_length=150, verbose_name="دسته‌بندی محیط")
    factor_text = models.CharField(max_length=400, verbose_name="شرح عامل تأثیرگذار")
    detail = models.TextField(blank=True, verbose_name="توضیح تفصیلی (راهنمای درک و امتیازدهی)")
    effect_type = models.CharField(max_length=30, blank=True, verbose_name="نوع اثر")
    scoring_guide = models.CharField(max_length=300, blank=True, verbose_name="راهنمای امتیازدهی")
    avg_score = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True, verbose_name="میانگین امتیاز")
    freq_high = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="فراوانی اثر بالا (۷-۸)")
    freq_very_high = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="فراوانی اثر بسیار بالا (۹-۱۰)")
    freq_total = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="جمع فراوانی اثرهای بالا")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-avg_score", "order"]
        verbose_name = "عامل محیطی"
        verbose_name_plural = "بانک عوامل محیطی"

    def __str__(self):
        return self.factor_text

    @property
    def score_color(self):
        if self.avg_score is None:
            return "var(--ink-faint)"
        if self.avg_score >= 8:
            return "#B0413E"
        if self.avg_score >= 6:
            return "#C97A2B"
        return "#3E7A52"

    @property
    def linked_cross_impact_factors(self):
        """تطابق متنی با عوامل موجود در ماتریس اثر متقابل (برای نمایش برچسب ردیابی)."""
        if not self.factor_text:
            return []
        needle = self.factor_text.split("(")[0].strip()
        matches = []
        for f in CrossImpactFactor.objects.all():
            hay = f.text.strip()
            if not hay or not needle:
                continue
            if hay in needle or needle in hay:
                matches.append(f)
        return matches

    def _matched_pestel_porter(self):
        """تطابق متنی این عامل با عامل معادلش در PESTEL یا Porter (فقط برای نمایش، نه رابطه‌ی دیتابیسی)."""
        if not self.factor_text:
            return None
        needle = self.factor_text.split("(")[0].strip()
        if not needle:
            return None
        for f in PestelFactor.objects.all():
            hay = f.text.strip()
            if hay and (hay in needle or needle in hay):
                return f
        for f in PorterForce.objects.all():
            hay = f.text.strip()
            if hay and (hay in needle or needle in hay):
                return f
        return None

    @property
    def related_stakeholders_display(self):
        """ذینفعانی که (از طریق عامل معادل در PESTEL یا Porter) به این عامل مرتبط‌اند — فقط نمایشی."""
        match = self._matched_pestel_porter()
        if match is None:
            return []
        if isinstance(match, PestelFactor):
            return list(match.related_stakeholders.all())
        return list(match.linked_stakeholders.all())

    @property
    def related_legal_requirements_display(self):
        """الزامات قانونی‌ای که (از طریق عامل معادل در PESTEL) به این عامل مرتبط‌اند — فقط نمایشی."""
        match = self._matched_pestel_porter()
        if isinstance(match, PestelFactor):
            return list(match.linked_legal_requirements.all())
        return []


class UserProfile(models.Model):
    """اطلاعات تکمیلی هر کاربر — نقش نمایشی و کسب‌وکار مرتبط (اطلاعاتی، نه محدودکننده‌ی دسترسی)."""
    ROLE_CHOICES = [
        ("admin", "ادمین کامل"),
        ("editor", "ویرایشگر"),
        ("viewer", "کارشناس (فقط مشاهده)"),
    ]
    user = models.OneToOneField(
        "auth.User", on_delete=models.CASCADE, related_name="profile", verbose_name="کاربر",
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default="viewer", verbose_name="نقش")
    business_unit = models.ForeignKey(
        "BusinessUnit", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="profile_users", verbose_name="کسب‌وکار مرتبط (اختیاری)",
    )
    phone = models.CharField(max_length=20, blank=True, verbose_name="تلفن (اختیاری)")

    def __str__(self):
        return f"پروفایل {self.user.get_full_name() or self.user.username}"


class AuditFinding(models.Model):
    """بانک نتایج ممیزی‌های انجام‌شده (داخلی/بیرونی) روی سامانه‌های مدیریتی سازمان."""
    TYPE_CHOICES = [
        ("strength", "نقاط قوت"),
        ("nonconformity", "عدم انطباق"),
        ("improvement", "توصیه بهبود"),
    ]
    MONTH_CHOICES = [
        ("farvardin", "فروردین"), ("ordibehesht", "اردیبهشت"), ("khordad", "خرداد"),
        ("tir", "تیر"), ("mordad", "مرداد"), ("shahrivar", "شهریور"),
        ("mehr", "مهر"), ("aban", "آبان"), ("azar", "آذر"),
        ("dey", "دی"), ("bahman", "بهمن"), ("esfand", "اسفند"),
    ]

    description = models.TextField(verbose_name="شرح")
    finding_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default="nonconformity", verbose_name="نوع")
    standard = models.CharField(max_length=200, blank=True, verbose_name="استاندارد مرتبط")
    owner = models.CharField(max_length=200, blank=True, verbose_name="مالک")
    executor = models.CharField(max_length=200, blank=True, verbose_name="مجری فرآیند")
    year = models.CharField(max_length=10, blank=True, verbose_name="سال")
    audit_period = models.CharField(max_length=20, choices=MONTH_CHOICES, blank=True, verbose_name="دوره ممیزی")
    corrective_action = models.TextField(blank=True, verbose_name="اقدام اصلاحی")
    related_initiative = models.ManyToManyField(
        "Initiative", blank=True, related_name="audit_findings", verbose_name="پروژه‌ها/اقدامات اصلاحی مرتبط (اختیاری)",
    )
    related_legal_requirement = models.ManyToManyField(
        "LegalRequirement", blank=True, related_name="audit_findings", verbose_name="الزامات قانونی مرتبط (اختیاری)",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-year", "-created_at"]
        verbose_name = "نتیجه ممیزی"
        verbose_name_plural = "نتایج ممیزی‌ها"

    def __str__(self):
        return self.description[:60]


def head_photo_path(instance, filename):
    import os
    import uuid
    ext = os.path.splitext(filename)[1].lower()[:6]
    return f"heads/{uuid.uuid4().hex}{ext}"


class OrgUnit(models.Model):
    """واحد سطح بالای چارت سازمانی — «مدیریت مستقل» (زیرمجموعه‌ی مستقیم مدیرعامل) یا «معاونت».
    قابل افزودن/حذف/تغییر ترتیب از پنل مدیریت، بدون نیاز به تغییر کد."""

    KIND_CHOICES = [
        ("ceo_direct", "مدیریت مستقل (زیرمجموعه‌ی مستقیم مدیرعامل)"),
        ("deputy", "معاونت"),
    ]

    name = models.CharField(max_length=200, unique=True, verbose_name="نام")
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default="deputy", verbose_name="نوع واحد")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش (راست به چپ)")
    has_scorecard = models.BooleanField(default=False, verbose_name="کارنامه عملکرد دارد")
    head_name = models.CharField(max_length=150, blank=True, verbose_name="نام مسئول (معاون/مدیر)")
    head_photo = models.FileField(upload_to=head_photo_path, blank=True, verbose_name="عکس مسئول")

    class Meta:
        ordering = ["kind", "order", "name"]
        verbose_name = "واحد سطح بالای چارت سازمانی"
        verbose_name_plural = "واحدهای سطح بالای چارت سازمانی (مدیریت‌های مستقل / معاونت‌ها)"

    def __str__(self):
        return self.name


def _norm_name(s):
    return re.sub(r"\s+", " ", str(s or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")).strip()


class Management(models.Model):
    """فهرست واحد «مدیریت‌ها» زیر هر معاونت/واحد چارت — منبع واحد نام مدیریت برای استراتژی‌های وظیفه‌ای و OKR.
    نام را از ادمین (یا دکمه تغییر نام صفحه OKR) عوض کنید؛ در هر دو بخش خودکار اعمال می‌شود."""

    org_unit = models.ForeignKey(OrgUnit, on_delete=models.PROTECT, related_name="managements", verbose_name="معاونت / واحد سازمانی")
    name = models.CharField(max_length=200, verbose_name="نام مدیریت")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")
    has_scorecard = models.BooleanField(default=False, verbose_name="کارنامه عملکرد دارد")
    scorecard_weight = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="وزن در کارنامه معاونت (٪)")
    head_name = models.CharField(max_length=150, blank=True, verbose_name="نام مسئول (مدیر)")
    head_photo = models.FileField(upload_to=head_photo_path, blank=True, verbose_name="عکس مسئول")

    class Meta:
        ordering = ["org_unit__kind", "org_unit__order", "order", "name"]
        unique_together = [("org_unit", "name")]
        verbose_name = "مدیریت"
        verbose_name_plural = "مدیریت‌ها (زیر هر معاونت)"

    def __str__(self):
        return f"{self.name} ({self.org_unit})"

    def save(self, *args, **kwargs):
        old = None
        old_unit = None
        if self.pk:
            row = Management.objects.filter(pk=self.pk).values_list("name", "org_unit_id").first()
            if row:
                old, old_unit = row
        super().save(*args, **kwargs)
        if old is not None and old != self.name:
            # نام تغییر کرد: متن نام در استراتژی‌ها و اهداف OKR وصل به همین مدیریت همگام شود
            self.functional_strategies.update(management=self.name)
            self.okr_objectives.update(management=self.name)
        if old_unit is not None and old_unit != self.org_unit_id:
            # معاونت مدیریت عوض شد: استراتژی‌ها و اهداف OKR این مدیریت هم به معاونت جدید بروند
            self.functional_strategies.update(org_unit_id=self.org_unit_id)
            self.okr_objectives.update(org_unit_id=self.org_unit_id)

    @classmethod
    def resolve(cls, org_unit_id, name):
        """مدیریتی با این نام (بدون حساسیت به ی/ي، نیم‌فاصله و فاصله اضافه) زیر این واحد؛ اگر نبود ساخته می‌شود."""
        name = str(name or "").strip()
        if not org_unit_id or not name:
            return None
        key = _norm_name(name)
        for m in cls.objects.filter(org_unit_id=org_unit_id):
            if _norm_name(m.name) == key:
                return m
        return cls.objects.create(org_unit_id=org_unit_id, name=name)


class FunctionalStrategy(models.Model):
    """استراتژی‌های وظیفه‌ای مدیریت‌ها — بر اساس چارت سازمانی (مدیرعامل ← معاونت‌ها/مدیریت‌های مستقل ← مدیریت‌ها).

    هر ردیف به هدف(های) نقشه استراتژیک (linked_objectives) و مستقیم به شاخص‌های عملیاتی
    مالک خودش (linked_operational_kpis) وصل می‌شود؛ پروژه‌های مرتبط زنده از طریق همین شاخص‌ها
    (Initiative.source_operational_kpi) خوانده می‌شوند."""

    org_unit = models.ForeignKey(
        OrgUnit, on_delete=models.PROTECT, related_name="functional_strategies",
        verbose_name="معاونت / واحد سازمانی",
    )
    management = models.CharField(max_length=200, verbose_name="مدیریت")
    management_ref = models.ForeignKey(
        "Management", null=True, blank=True, on_delete=models.PROTECT, related_name="functional_strategies",
        verbose_name="مدیریت (فهرست)",
    )
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب در مدیریت")
    title = models.CharField(max_length=400, verbose_name="عنوان استراتژی وظیفه‌ای")
    detail = models.TextField(blank=True, verbose_name="شرح (اقدام / فرآیند / نتیجه)")
    business_unit_text = models.CharField(
        max_length=300, blank=True, verbose_name="کسب‌وکار مرتبط (متن اصلی فایل، قدیمی)",
    )
    objective_text = models.CharField(
        max_length=500, blank=True, verbose_name="هدف بالادستی (متن اصلی فایل، قدیمی)",
    )
    basis = models.TextField(blank=True, verbose_name="مبنا / استناد")
    linked_objectives = models.ManyToManyField(
        StrategicObjective, blank=True, related_name="functional_strategies",
        verbose_name="اهداف نقشه استراتژیک مرتبط",
    )
    linked_operational_kpis = models.ManyToManyField(
        "OperationalKPI", blank=True, related_name="functional_strategies",
        verbose_name="شاخص‌های عملیاتی مرتبط",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["org_unit", "management", "order"]
        verbose_name = "استراتژی وظیفه‌ای"
        verbose_name_plural = "استراتژی‌های وظیفه‌ای"

    def __str__(self):
        return f"{self.management} — {self.title}"

    def save(self, *args, **kwargs):
        m = Management.resolve(self.org_unit_id, self.management)
        if m:
            self.management_ref = m
            self.management = m.name
        super().save(*args, **kwargs)

    @property
    def resolved_kpis(self):
        """شاخص‌های عملیاتی که مستقیم به همین استراتژی وظیفه‌ای وصل شده‌اند، به‌همراه
        هدف/عملکرد/درصد تحقق ۱۴۰۵ هر شاخص برای نمایش کمی در هاور."""
        out = []
        for k in self.linked_operational_kpis.all():
            out.append({
                "code": k.department or "", "label": str(k),
                "target": k.target_1405, "actual": k.actual_1405,
                "pct": k.manual_progress_value if k.manual_progress_value is not None else k.progress_pct_1405,
            })
        return out

    @property
    def resolved_initiatives(self):
        """پروژه‌ها/اقدامات مرتبط، از طریق شاخص‌های عملیاتی همین استراتژی (بدون تکرار):
        هر پروژه‌ای که یکی از این شاخص‌ها را به‌عنوان «شاخص عملیاتی مبنا» دارد."""
        seen, out = set(), []
        for k in self.linked_operational_kpis.all():
            for init in k.initiatives.all():
                if init.pk not in seen:
                    seen.add(init.pk)
                    out.append(init)
        return out

    @property
    def match_class(self):
        """قوی: حداقل یک هدف نقشه و حداقل یک شاخص عملیاتی مستقیم دارد. در غیر این صورت: ناقص."""
        return "strong" if (self.linked_objectives.all() and self.linked_operational_kpis.all()) else "none"


def _okr_num(v):
    """عدد را از متن آزاد هدف/عملکرد شاخص (ارقام فارسی/انگلیسی، جداکننده هزارگان، درصد) استخراج می‌کند."""
    import re
    if v is None:
        return None
    t = str(v).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٫٬", "0123456789..")).replace(",", "").replace("%", "").strip()
    m = re.search(r"-?\d+(\.\d+)?", t)
    return float(m.group()) if m else None


class OKRObjective(models.Model):
    """هدف (Objective) در سه سطح: شرکت ← معاونت ← مدیریت. هر هدف چند نتیجه کلیدی دارد."""

    LEVEL_CHOICES = [("company", "شرکت"), ("deputy", "معاونت"), ("management", "مدیریت")]

    level = models.CharField(max_length=12, choices=LEVEL_CHOICES, verbose_name="سطح")
    code = models.CharField(max_length=30, unique=True, verbose_name="کد هدف")
    title = models.CharField(max_length=500, verbose_name="عنوان هدف")
    org_unit = models.ForeignKey(
        OrgUnit, null=True, blank=True, on_delete=models.PROTECT, related_name="okr_objectives",
        verbose_name="معاونت / واحد سازمانی",
    )
    management = models.CharField(max_length=200, blank=True, verbose_name="مدیریت (فقط سطح مدیریت)")
    management_ref = models.ForeignKey(
        "Management", null=True, blank=True, on_delete=models.PROTECT, related_name="okr_objectives",
        verbose_name="مدیریت (فهرست)",
    )
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children",
        verbose_name="هدف بالادستی",
    )
    parent_text = models.CharField(max_length=500, blank=True, verbose_name="هدف بالادستی (متن، وقتی هدفی با آن کد نیست)")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")
    scorecard_weight = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="وزن در کارنامه (٪)")

    class Meta:
        ordering = ["level", "org_unit__order", "management", "order", "code"]
        verbose_name = "هدف OKR"
        verbose_name_plural = "اهداف OKR"

    def __str__(self):
        return f"{self.code} — {self.title[:60]}"

    def save(self, *args, **kwargs):
        if self.level == "management" and self.org_unit_id and (self.management or "").strip():
            m = Management.resolve(self.org_unit_id, self.management)
            self.management_ref = m
            self.management = m.name
        super().save(*args, **kwargs)


class OKRKeyResult(models.Model):
    """نتیجه کلیدی (KR). هدف و عملکرد از شاخص سیستم (عملیاتی یا کلان) همان لحظه خوانده می‌شود."""

    objective = models.ForeignKey(OKRObjective, on_delete=models.CASCADE, related_name="key_results", verbose_name="هدف")
    code = models.CharField(max_length=40, blank=True, verbose_name="کد")
    title = models.CharField(max_length=500, verbose_name="عنوان نتیجه کلیدی")
    operational_kpi = models.ForeignKey(
        "OperationalKPI", null=True, blank=True, on_delete=models.SET_NULL, related_name="okr_key_results",
        verbose_name="شاخص عملیاتی",
    )
    company_kpi = models.ForeignKey(
        "CompanyKPI", null=True, blank=True, on_delete=models.SET_NULL, related_name="okr_key_results",
        verbose_name="شاخص کلان",
    )
    lower_is_better = models.BooleanField(default=False, verbose_name="کمتر بهتر است (↓)")
    weight = models.PositiveSmallIntegerField(default=100, verbose_name="وزن")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")
    # متن «از ... به ...» که در انتهای عنوان نمایش داده می‌شود (فقط نمایشی؛ از اکسل وارد می‌شود)
    ft_w1 = models.CharField(max_length=30, blank=True, default="", verbose_name="کلمه اول (پیش‌فرض: از)")
    ft_v1 = models.CharField(max_length=60, blank=True, default="", verbose_name="مقدار اول")
    ft_w2 = models.CharField(max_length=30, blank=True, default="", verbose_name="کلمه دوم (پیش‌فرض: به)")
    ft_v2 = models.CharField(max_length=60, blank=True, default="", verbose_name="مقدار دوم")
    ft_unit = models.CharField(max_length=40, blank=True, default="", verbose_name="واحد مقدار")

    class Meta:
        ordering = ["objective", "order", "id"]
        verbose_name = "نتیجه کلیدی OKR"
        verbose_name_plural = "نتایج کلیدی OKR"

    def __str__(self):
        return f"{self.code} — {self.title[:60]}"

    @property
    def display_title(self):
        """عنوان + «از X به Y واحد». هر کلمه فقط وقتی می‌آید که مقدارش پر باشد؛ واحد یک‌بار در آخر."""
        v1, v2 = (self.ft_v1 or "").strip(), (self.ft_v2 or "").strip()
        parts = []
        if v1:
            parts += [(self.ft_w1 or "").strip() or "از", v1]
        if v2:
            parts += [(self.ft_w2 or "").strip() or "به", v2]
        if parts and (self.ft_unit or "").strip():
            parts.append(self.ft_unit.strip())
        return (self.title + " " + " ".join(parts)).strip() if parts else self.title

    # ---- شاخص‌های KR (چندشاخصی). فیلدهای operational_kpi/company_kpi/lower_is_better
    # آینه‌ی «شاخص اول» هستند تا کارنامه، چاپ و ... مثل قبل کار کنند (sync_legacy).
    @property
    def links(self):
        return list(self.kpi_links.all())

    @property
    def kpi(self):
        ls = self.links
        if ls:
            return ls[0].kpi
        return self.operational_kpi or self.company_kpi

    @property
    def kpi_code(self):
        ls = [l.kpi_code for l in self.links if l.kpi]
        if ls:
            return "، ".join(ls)
        k = self.operational_kpi or self.company_kpi
        return k.code if k else ""

    @property
    def kpi_title(self):
        ls = [l.kpi_title for l in self.links if l.kpi]
        if ls:
            return " + ".join(ls)
        return self.operational_kpi.title if self.operational_kpi_id else (self.company_kpi.name if self.company_kpi_id else "")

    @property
    def target(self):
        ls = [l for l in self.links if l.kpi]
        return ls[0].target if len(ls) == 1 else None

    @property
    def actual(self):
        ls = [l for l in self.links if l.kpi]
        return ls[0].actual if len(ls) == 1 else None

    @property
    def pct(self):
        """درصد تحقق = میانگین وزنی درصد تحقق شاخص‌های KR (شاخص بدون داده یا وزن صفر کنار می‌رود)."""
        s = w = 0
        for l in self.links:
            p = l.pct
            if p is not None and l.weight > 0:
                s += p * l.weight
                w += l.weight
        return round(s / w) if w else None

    def sync_legacy(self):
        """فیلدهای قدیمی را با شاخص اول هم‌گام می‌کند."""
        ls = self.links
        first = ls[0] if ls else None
        self.operational_kpi_id = first.operational_kpi_id if first else None
        self.company_kpi_id = first.company_kpi_id if first else None
        self.lower_is_better = bool(first.lower_is_better) if first else False
        OKRKeyResult.objects.filter(pk=self.pk).update(
            operational_kpi=self.operational_kpi_id, company_kpi=self.company_kpi_id,
            lower_is_better=self.lower_is_better)


class OKRKeyResultKPI(models.Model):
    """یک شاخص سیستم که به یک نتیجه کلیدی وصل است؛ با وزن و جهت (کمتر بهتر) مخصوص خودش."""

    key_result = models.ForeignKey(OKRKeyResult, on_delete=models.CASCADE, related_name="kpi_links", verbose_name="نتیجه کلیدی")
    operational_kpi = models.ForeignKey(
        "OperationalKPI", null=True, blank=True, on_delete=models.CASCADE, related_name="okr_kr_links", verbose_name="شاخص عملیاتی")
    company_kpi = models.ForeignKey(
        "CompanyKPI", null=True, blank=True, on_delete=models.CASCADE, related_name="okr_kr_links", verbose_name="شاخص کلان")
    lower_is_better = models.BooleanField(default=False, verbose_name="کمتر بهتر است (↓)")
    weight = models.PositiveSmallIntegerField(default=100, verbose_name="وزن")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")

    class Meta:
        ordering = ["key_result", "order", "id"]
        verbose_name = "شاخص نتیجه کلیدی"
        verbose_name_plural = "شاخص‌های نتایج کلیدی"

    def __str__(self):
        return f"{self.key_result.code} ← {self.kpi_code}"

    @property
    def kpi(self):
        return self.operational_kpi or self.company_kpi

    @property
    def kpi_code(self):
        k = self.kpi
        return k.code if k else ""

    @property
    def kpi_title(self):
        return self.operational_kpi.title if self.operational_kpi_id else (self.company_kpi.name if self.company_kpi_id else "")

    @property
    def target(self):
        k = self.kpi
        return _okr_num(k.target_1405) if k else None

    @property
    def actual(self):
        k = self.kpi
        return _okr_num(k.actual_1405) if k else None

    @property
    def pct(self):
        """درصد تحقق: هدف/عملکرد لحظه‌ای شاخص؛ بدون شاخص یا بدون عدد → None."""
        t, a = self.target, self.actual
        if not self.kpi or t is None or a is None:
            return None
        if self.lower_is_better:
            if a <= 0:
                return 150 if t >= 0 else None
            if t <= 0:
                return 0
            return max(0, min(round(t / a * 100), 150))
        if t == 0:
            return None
        return max(0, min(round(a / t * 100), 150))


class SectionVisibility(models.Model):
    """تنظیم نمایش عمومی/خصوصی هر بخش از سامانه برای کاربر مهمان (بدون ورود).
    کلید (key) با کلیدهای VISIBILITY_SECTIONS در permission_sections.py مطابقت دارد.
    اگر برای یک کلید ردیفی وجود نداشته باشد، رفتار پیش‌فرض «عمومی» است (سازگار با
    رفتار قبلی سامانه که هیچ بخشی قفل نبود)."""

    key = models.CharField(max_length=60, unique=True, verbose_name="کلید بخش")
    label = models.CharField(max_length=150, blank=True, verbose_name="عنوان نمایشی")
    is_public = models.BooleanField(default=True, verbose_name="نمایش برای کاربر مهمان (بدون ورود)")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین تغییر")

    class Meta:
        ordering = ["label"]
        verbose_name = "دسترسی عمومی بخش"
        verbose_name_plural = "تنظیمات دسترسی عمومی بخش‌ها"

    def __str__(self):
        return f"{self.label or self.key} — {'عمومی' if self.is_public else 'قفل (فقط کاربر عضو)'}"


class BusinessCanvasItem(models.Model):
    """یک مورد (برگه) در یکی از ۹ بلوک «بوم کسب‌وکار» (اوستروالدر) برای هر کسب‌وکار."""
    BLOCK_CHOICES = [
        ("partners", "شرکای کلیدی"),
        ("activities", "فعالیت‌های کلیدی"),
        ("resources", "منابع کلیدی"),
        ("value", "پیشنهاد ارزش"),
        ("relations", "ارتباط با مشتری"),
        ("channels", "کانال‌ها"),
        ("segments", "بخش‌های مشتریان"),
        ("costs", "ساختار هزینه"),
        ("revenue", "جریان‌های درآمدی"),
    ]
    STATUS_CHOICES = [("approved", "تأیید شده"), ("draft", "پیش‌نویس (نیازمند تأیید)")]

    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.CASCADE, related_name="canvas_items", verbose_name="کسب‌وکار",
    )
    block = models.CharField(max_length=12, choices=BLOCK_CHOICES, verbose_name="بلوک")
    text = models.CharField(max_length=300, verbose_name="متن")
    note = models.TextField(blank=True, default="", verbose_name="توضیح / منبع")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="approved", verbose_name="وضعیت")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["business_unit", "block", "order", "id"]
        verbose_name = "مورد بوم کسب‌وکار"
        verbose_name_plural = "موارد بوم کسب‌وکار"

    def __str__(self):
        return f"{self.business_unit} — {self.get_block_display()}: {self.text[:40]}"


# ---------------- کارنامه عملکرد ----------------

class ScorecardConfig(models.Model):
    """تنظیمات سراسری کارنامه (یک ردیف): عنوان و وزن چهار بخش بالای کارنامه، توضیحات، امضاها و ماه فعال."""

    title_1 = models.CharField(max_length=200, default="امتیاز دستیابی به اهداف OKR مدیریت", verbose_name="عنوان ردیف ۱ (OKR)")
    title_2 = models.CharField(max_length=200, default="امتیاز دستیابی به اهداف شاخص‌های سازمان", verbose_name="عنوان ردیف ۲ (سازمان)")
    title_3 = models.CharField(max_length=200, default="امتیاز میزان پیشرفت پروژه‌های طرح +۱۰۰", verbose_name="عنوان ردیف ۳ (پروژه‌ها)")
    title_4 = models.CharField(max_length=200, default="امتیاز رابط در نظام ارزیابی عملکرد و ارائه گزارشات مدیر طرح +۱۰۰", verbose_name="عنوان ردیف ۴ (رابط)")
    weight_1 = models.PositiveSmallIntegerField(default=45, verbose_name="وزن ردیف ۱ (٪)")
    weight_2 = models.PositiveSmallIntegerField(default=30, verbose_name="وزن ردیف ۲ (٪)")
    weight_3 = models.PositiveSmallIntegerField(default=15, verbose_name="وزن ردیف ۳ (٪)")
    weight_4 = models.PositiveSmallIntegerField(default=10, verbose_name="وزن ردیف ۴ (٪)")
    liaison_title = models.CharField(max_length=200, default="امتیاز نظام برنامه‌ریزی و نظارت راهبردی", verbose_name="عنوان جدول رابط")
    notes = models.TextField(blank=True, verbose_name="توضیحات انتهای کارنامه (هر خط یک مورد)")
    signatures = models.TextField(blank=True, default="", verbose_name="امضاها (JSON: عنوان، سمت، نام)")
    sig1_title = models.CharField(max_length=100, blank=True, default="تهیه‌کننده", verbose_name="امضا ۱: عنوان")
    sig1_role = models.CharField(max_length=150, blank=True, default="مدیر برنامه‌ریزی و نظارت راهبردی", verbose_name="امضا ۱: سمت / نام")
    sig2_title = models.CharField(max_length=100, blank=True, default="تأییدکننده", verbose_name="امضا ۲: عنوان")
    sig2_role = models.CharField(max_length=150, blank=True, default="معاون طرح و برنامه", verbose_name="امضا ۲: سمت / نام")
    sig3_title = models.CharField(max_length=100, blank=True, default="تصویب‌کننده", verbose_name="امضا ۳: عنوان")
    sig3_role = models.CharField(max_length=150, blank=True, default="مدیرعامل", verbose_name="امضا ۳: سمت / نام")
    period_year = models.PositiveSmallIntegerField(default=1405, verbose_name="سال کارنامه (شمسی)")
    period_month = models.PositiveSmallIntegerField(default=1, verbose_name="ماه کارنامه (۱ تا ۱۲)")
    empty_as_zero = models.BooleanField(default=False, verbose_name="هدف بدون داده صفر حساب شود (وگرنه از مخرج حذف می‌شود)")
    project_page_limit = models.PositiveSmallIntegerField(default=24, verbose_name="آستانه انتقال جدول پروژه‌ها به صفحه بعد (چاپ)")
    use_org_score = models.BooleanField(default=True, verbose_name="ردیف «امتیاز اهداف سازمان (شرکت مادر)» در کارنامه حساب شود")

    class Meta:
        verbose_name = "تنظیمات کارنامه"
        verbose_name_plural = "تنظیمات کارنامه"

    def __str__(self):
        return "تنظیمات کارنامه"

    @property
    def sig_list(self):
        """فهرست امضاها [{t, r, n}]: از ستون signatures، وگرنه از سه امضای قدیمی."""
        import json
        try:
            lst = json.loads(self.signatures) if self.signatures else None
        except ValueError:
            lst = None
        if isinstance(lst, list):
            return [{"t": str(x.get("t", "")), "r": str(x.get("r", "")), "n": str(x.get("n", ""))} for x in lst if isinstance(x, dict)]
        return [{"t": self.sig1_title, "r": self.sig1_role, "n": ""},
                {"t": self.sig2_title, "r": self.sig2_role, "n": ""},
                {"t": self.sig3_title, "r": self.sig3_role, "n": ""}]

    @classmethod
    def get(cls):
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create(notes=cls.DEFAULT_NOTES)
        return obj

    DEFAULT_NOTES = (
        "امتیاز دستیابی به اهداف شاخص‌های سازمان همان امتیاز اعلامی شرکت مادر در کارنامه عملکرد شرکت است.\n"
        "برای اهدافی که تحقق آن‌ها کمتر از ۹۰٪ است، فرم تحلیل عملکرد باید توسط مالک هدف تکمیل و برای دفتر طرح و برنامه ارسال شود."
    )

    @property
    def weights(self):
        return [self.weight_1, self.weight_2, self.weight_3, self.weight_4]

    @property
    def titles(self):
        return [self.title_1, self.title_2, self.title_3, self.title_4]


class ScorecardPeriod(models.Model):
    """داده‌ی ماهانه‌ی مشترک همه‌ی کارنامه‌ها: نمره‌ی شرکت مادر و تاریخ تهیه."""
    year = models.PositiveSmallIntegerField(verbose_name="سال")
    month = models.PositiveSmallIntegerField(verbose_name="ماه")
    org_score = models.FloatField(null=True, blank=True, verbose_name="امتیاز شاخص‌های سازمان (شرکت مادر)")
    prepared_date = models.CharField(max_length=20, blank=True, verbose_name="تاریخ تهیه")

    class Meta:
        unique_together = [("year", "month")]
        verbose_name = "ماه کارنامه"
        verbose_name_plural = "ماه‌های کارنامه"


class ScorecardOwnerConfig(models.Model):
    """جایگزینی وزن چهار بخش برای یک کارنامه (خالی = وزن سراسری). owner_key: u<id> معاونت، m<id> مدیریت."""
    owner_key = models.CharField(max_length=20, unique=True, verbose_name="کلید واحد")
    weight_1 = models.PositiveSmallIntegerField(null=True, blank=True)
    weight_2 = models.PositiveSmallIntegerField(null=True, blank=True)
    weight_3 = models.PositiveSmallIntegerField(null=True, blank=True)
    weight_4 = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        verbose_name = "وزن اختصاصی کارنامه"
        verbose_name_plural = "وزن‌های اختصاصی کارنامه"


class ScorecardEntry(models.Model):
    """ثبت دستی ماهانه‌ی یک کارنامه: امتیاز ماه گذشته."""
    owner_key = models.CharField(max_length=20, verbose_name="کلید واحد")
    year = models.PositiveSmallIntegerField(verbose_name="سال")
    month = models.PositiveSmallIntegerField(verbose_name="ماه")
    prev_score = models.FloatField(null=True, blank=True, verbose_name="امتیاز ماه گذشته")

    class Meta:
        unique_together = [("owner_key", "year", "month")]
        verbose_name = "ثبت ماهانه کارنامه"
        verbose_name_plural = "ثبت‌های ماهانه کارنامه"


class LiaisonTopic(models.Model):
    title = models.CharField(max_length=200, verbose_name="موضوع")
    base_score = models.PositiveSmallIntegerField(default=50, verbose_name="امتیاز پایه")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "موضوع امتیاز رابط"
        verbose_name_plural = "موضوع‌های امتیاز رابط"

    def __str__(self):
        return self.title


class LiaisonParam(models.Model):
    topic = models.ForeignKey(LiaisonTopic, on_delete=models.CASCADE, related_name="params", verbose_name="موضوع")
    text = models.CharField(max_length=500, verbose_name="شرح پارامتر")
    max_score = models.PositiveSmallIntegerField(default=10, verbose_name="حداکثر امتیاز")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")

    class Meta:
        ordering = ["topic__order", "order", "id"]
        verbose_name = "پارامتر امتیاز رابط"
        verbose_name_plural = "پارامترهای امتیاز رابط"

    def __str__(self):
        return self.text[:60]


class LiaisonScore(models.Model):
    """امتیاز کسب‌شده‌ی یک پارامتر رابط برای یک کارنامه در یک ماه (ثبت دستی)."""
    owner_key = models.CharField(max_length=20, verbose_name="کلید واحد")
    year = models.PositiveSmallIntegerField(verbose_name="سال")
    month = models.PositiveSmallIntegerField(verbose_name="ماه")
    param = models.ForeignKey(LiaisonParam, on_delete=models.CASCADE, related_name="scores", verbose_name="پارامتر")
    earned = models.FloatField(default=0, verbose_name="امتیاز کسب‌شده")

    class Meta:
        unique_together = [("owner_key", "year", "month", "param")]
        verbose_name = "امتیاز رابط"
        verbose_name_plural = "امتیازهای رابط"


class ScorecardProject(models.Model):
    """پروژه/اقدامی که در کارنامه‌ی یک واحد می‌آید (انتخاب مدیر سیستم)."""
    owner_key = models.CharField(max_length=20, verbose_name="کلید واحد")
    initiative = models.ForeignKey("Initiative", on_delete=models.CASCADE, related_name="scorecard_links", verbose_name="پروژه")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")

    class Meta:
        unique_together = [("owner_key", "initiative")]
        ordering = ["owner_key", "order", "id"]
        verbose_name = "پروژه‌ی کارنامه"
        verbose_name_plural = "پروژه‌های کارنامه"


class ScorecardProjectMonth(models.Model):
    """اعداد ماهانه‌ی یک پروژه در کارنامه: برنامه‌ای، واقعی، واقعی ماه قبل و توضیح (ثبت دستی)."""
    link = models.ForeignKey(ScorecardProject, on_delete=models.CASCADE, related_name="months", verbose_name="پروژه‌ی کارنامه")
    year = models.PositiveSmallIntegerField(verbose_name="سال")
    month = models.PositiveSmallIntegerField(verbose_name="ماه")
    plan = models.FloatField(default=100, verbose_name="برنامه‌ای ماه")
    actual = models.FloatField(default=0, verbose_name="واقعی ماه")
    prev = models.FloatField(null=True, blank=True, verbose_name="واقعی ماه قبل")
    note = models.CharField(max_length=300, blank=True, verbose_name="توضیحات")

    class Meta:
        unique_together = [("link", "year", "month")]
        verbose_name = "اعداد ماهانه پروژه‌ی کارنامه"
        verbose_name_plural = "اعداد ماهانه پروژه‌های کارنامه"


class ScorecardSnapshot(models.Model):
    """نسخه‌ی ثابت (نهایی‌شده) کارنامه‌ی یک واحد در یک ماه؛ با نهایی‌سازی ماه برای همه‌ی واحدها ساخته می‌شود."""

    owner_key = models.CharField(max_length=20, db_index=True, verbose_name="کلید واحد")
    year = models.PositiveSmallIntegerField(verbose_name="سال")
    month = models.PositiveSmallIntegerField(verbose_name="ماه")
    data = models.TextField(verbose_name="داده‌ی کارنامه (JSON)")
    finalized_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان نهایی‌سازی")
    finalized_by = models.CharField(max_length=150, blank=True, verbose_name="نهایی‌کننده")

    class Meta:
        unique_together = [("owner_key", "year", "month")]
        permissions = [("finalize_scorecard", "نهایی‌سازی، بازگشایی و حذف ماه کارنامه")]
        verbose_name = "نسخه نهایی کارنامه"
        verbose_name_plural = "نسخه‌های نهایی کارنامه"

    def __str__(self):
        return f"{self.owner_key} {self.year}/{self.month}"
