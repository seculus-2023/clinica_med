from django.db import migrations


def liberar_perfis(apps, schema_editor):
    """Módulo novo: quem já tinha acesso ao estoque recebe o mesmo nível na farmácia."""
    Perfil = apps.get_model('contas', 'Perfil')
    for perfil in Perfil.objects.all():
        if 'farmacia' in perfil.permissoes:
            continue
        nivel = perfil.permissoes.get('estoque', 'nenhum')
        if perfil.permissoes.get('administrativo') == 'editar':
            nivel = 'editar'
        if nivel != 'nenhum':
            perfil.permissoes['farmacia'] = nivel
            perfil.save(update_fields=['permissoes'])


class Migration(migrations.Migration):
    dependencies = [('farmacia', '0001_initial'), ('contas', '0001_initial')]
    operations = [migrations.RunPython(liberar_perfis, migrations.RunPython.noop)]
