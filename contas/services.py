from .models import MODULOS, Perfil


def _perms(**niveis):
    """Todos os módulos sem acesso, exceto os informados."""
    return {m: niveis.get(m, 'nenhum') for m, _ in MODULOS}


# nome: (permissões, médico vê só a própria agenda, usa o menu do médico, descrição)
PERFIS_PADRAO = {
    'Administrador': ({m: 'editar' for m, _ in MODULOS}, False, False,
                      'Acesso total à clínica (inclusive o Consultório, se o usuário for médico)'),
    'Médico': (_perms(dashboard='ver', agenda='editar', consultorio='editar', internacao='editar', cadastros='ver', sessoes='ver',
                      estoque='ver', farmacia='ver', prontuario='ver', documentos='editar', callcenter='ver',
                      relatorios='ver'), True, True, 'Consultório, internações, própria agenda, prescrições e documentos'),
    'Enfermagem': (_perms(dashboard='ver', agenda='editar', internacao='editar', escala='ver', cadastros='ver', sessoes='ver', estoque='ver',
                          farmacia='editar', prontuario='ver', documentos='ver', callcenter='ver'), False, False,
                   'Acolhimento, mapa de leitos, administração de medicamentos, escala e consulta ao prontuário'),
    'Recepção': (_perms(dashboard='ver', agenda='editar', internacao='editar', cadastros='editar', sessoes='editar', estoque='ver',
                        farmacia='editar', financeiro='ver', convenios='ver', documentos='ver', callcenter='editar',
                        relatorios='ver'), False, False, 'Agenda, cadastros, internação (admissão e alta) e atendimento'),
    'Farmácia': (_perms(dashboard='ver', internacao='ver', cadastros='ver', estoque='editar', farmacia='editar', documentos='ver',
                        relatorios='ver'), False, False, 'Dispensação de medicamentos, estoque e controlados'),
    'Financeiro': (_perms(dashboard='ver', agenda='ver', internacao='ver', cadastros='ver', sessoes='editar', estoque='editar',
                          farmacia='editar', financeiro='editar', convenios='editar', callcenter='ver',
                          relatorios='ver'), False, False, 'Financeiro, estoque e pacotes'),
    'Call center': (_perms(dashboard='ver', agenda='editar', cadastros='ver', sessoes='ver', callcenter='editar'),
                    False, False, 'Contato com pacientes'),
}


def preparar_clinica(clinica):
    """Perfis de acesso, modelos de prontuário e catálogo de exames para uma clínica nova."""
    from prontuario.padroes import criar_exames_padrao, criar_modelos_padrao
    perfis = criar_perfis_padrao(clinica)
    criar_modelos_padrao(clinica)
    criar_exames_padrao(clinica)
    from prontuario.termos import criar_termos_padrao
    criar_termos_padrao(clinica)
    return perfis


def criar_perfis_padrao(clinica, modelo=Perfil):
    criados = {}
    for nome, (perms, propria, menu, desc) in PERFIS_PADRAO.items():
        p, _ = modelo.objects.get_or_create(
            clinica=clinica, nome=nome,
            defaults={'permissoes': perms, 'apenas_propria_agenda': propria, 'menu_consultorio': menu,
                      'descricao': desc})
        criados[nome] = p
    return criados
