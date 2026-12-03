from django.db import migrations

# nível do novo módulo nos perfis que já existem (pelo nome do perfil padrão)
NIVEL_PADRAO = {'administrador': 'editar', 'médico': 'editar', 'medico': 'editar', 'enfermagem': 'editar',
                'recepção': 'editar', 'recepcao': 'editar', 'farmácia': 'ver', 'farmacia': 'ver',
                'financeiro': 'ver'}


def liberar_modulo(apps, schema_editor):
    Perfil = apps.get_model('contas', 'Perfil')
    for p in Perfil.objects.all():
        perms = dict(p.permissoes or {})
        if 'internacao' in perms:
            continue
        nivel = NIVEL_PADRAO.get(p.nome.strip().lower())
        if nivel is None:
            nivel = 'editar' if perms.get('administrativo') == 'editar' else 'nenhum'
        perms['internacao'] = nivel
        p.permissoes = perms
        p.save(update_fields=['permissoes'])


class Migration(migrations.Migration):
    dependencies = [
        ('internacao', '0001_initial'),
        ('contas', '0006_perfil_consultorio'),
    ]

    operations = [migrations.RunPython(liberar_modulo, migrations.RunPython.noop)]
