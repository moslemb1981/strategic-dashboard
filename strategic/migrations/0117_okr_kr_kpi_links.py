import django.db.models.deletion
from django.db import migrations, models


def copy_links(apps, schema_editor):
    KR = apps.get_model("strategic", "OKRKeyResult")
    Link = apps.get_model("strategic", "OKRKeyResultKPI")
    for kr in KR.objects.all():
        if kr.operational_kpi_id or kr.company_kpi_id:
            Link.objects.create(
                key_result=kr, operational_kpi_id=kr.operational_kpi_id, company_kpi_id=kr.company_kpi_id,
                lower_is_better=kr.lower_is_better, weight=100, order=1)


class Migration(migrations.Migration):
    dependencies = [("strategic", "0116_scorecard_use_org_score")]
    operations = [
        migrations.CreateModel(
            name="OKRKeyResultKPI",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("lower_is_better", models.BooleanField(default=False, verbose_name="کمتر بهتر است (↓)")),
                ("weight", models.PositiveSmallIntegerField(default=100, verbose_name="وزن")),
                ("order", models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب")),
                ("company_kpi", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="okr_kr_links", to="strategic.companykpi", verbose_name="شاخص کلان")),
                ("key_result", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="kpi_links", to="strategic.okrkeyresult", verbose_name="نتیجه کلیدی")),
                ("operational_kpi", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="okr_kr_links", to="strategic.operationalkpi", verbose_name="شاخص عملیاتی")),
            ],
            options={"verbose_name": "شاخص نتیجه کلیدی", "verbose_name_plural": "شاخص‌های نتایج کلیدی", "ordering": ["key_result", "order", "id"]},
        ),
        migrations.RunPython(copy_links, migrations.RunPython.noop),
    ]
