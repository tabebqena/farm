from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("app_audit", "0004_auditrevision_db_event"),
    ]

    operations = [
        migrations.RunSQL(
            sql="DROP TABLE IF EXISTS app_replay_replayrun;",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
