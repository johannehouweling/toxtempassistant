from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("toxtempass", "0053_personal_mcp_grant")]
    operations = [
        migrations.AddField(
            model_name="personalmcpgrant",
            name="allow_creation",
            field=models.BooleanField(default=False),
        )
    ]
