"""Consultório: abre o atendimento a partir da agenda e emite os documentos ligados a ele."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from agenda.models import Agendamento
from documentos.models import Documento, ItemPrescricao, ModeloDocumento
from prontuario.models import Atendimento, ModeloProntuario


class ErroConsultorio(Exception):
    pass


ATENDIVEIS = ('agendado', 'confirmado', 'aguardando', 'em_atendimento')


def _fmt_data(d):
    return d.strftime('%d/%m/%Y')


# ------------------------------------------------------------------ atendimento
def modelo_padrao(medico):
    return ModeloProntuario.objects.filter(clinica=medico.clinica, ativo=True,
                                           especialidade__in=medico.especialidades.all()).first()


def _novo_atendimento(medico, paciente, usuario, agendamento=None):
    modelo = modelo_padrao(medico)
    ultimo = Atendimento.objects.filter(paciente=paciente, altura__isnull=False).first()
    tipo = 'consulta'
    if agendamento is not None:
        if agendamento.pacote_id:
            tipo = 'sessao'
        elif agendamento.teleconsulta:
            tipo = 'teleconsulta'
    return Atendimento.objects.create(
        clinica=medico.clinica, paciente=paciente, medico=medico, agendamento=agendamento, tipo=tipo,
        criado_por=usuario, modelo=modelo, altura=ultimo.altura if ultimo else None,
        hda=modelo.queixa_padrao if modelo else '', exame_fisico=modelo.exame_fisico_padrao if modelo else '',
        conduta=modelo.conduta_padrao if modelo else '')


def iniciar(ag, medico, usuario):
    """Abre (ou retoma) o atendimento do agendamento e marca o paciente como em atendimento."""
    if ag.medico_id != medico.pk:
        raise ErroConsultorio('Este agendamento é de outro profissional.')
    with transaction.atomic():
        ag = Agendamento.objects.select_for_update().get(pk=ag.pk)
        a = Atendimento.objects.filter(agendamento=ag).first()
        if a is None:
            if ag.status not in ATENDIVEIS:
                raise ErroConsultorio(f'Agendamento {ag.get_status_display().lower()}: não pode ser atendido.')
            a = _novo_atendimento(medico, ag.paciente, usuario, ag)
        if ag.status in ('agendado', 'confirmado', 'aguardando'):
            from agenda.services import mudar_status
            mudar_status(ag, 'em_atendimento', origem='medico')
    return a


def iniciar_avulso(paciente, medico, usuario):
    """Atendimento sem agendamento (encaixe, intercorrência)."""
    return _novo_atendimento(medico, paciente, usuario)


def finalizar(a):
    if a.finalizado:
        raise ErroConsultorio('Atendimento já finalizado.')
    a.status, a.finalizado_em = 'finalizado', timezone.now()
    a.save(update_fields=['status', 'finalizado_em', 'atualizado_em'])
    ag = a.agendamento
    if ag and ag.status not in ('concluido', 'cancelado'):
        from agenda.services import mudar_status
        mudar_status(ag, 'concluido', origem='medico')


# ------------------------------------------------------------------ documentos
def _documento(a, tipo, **campos):
    return Documento.objects.create(clinica=a.clinica, paciente=a.paciente, medico=a.medico,
                                    agendamento=a.agendamento, atendimento=a, tipo=tipo, **campos)


def prescrever(a, itens, orientacoes=''):
    """Emite a receita. Medicamentos controlados vão para um receituário de controle especial separado.

    itens: [{'medicamento': Medicamento|None, 'descricao': str, 'quantidade': str, 'posologia': str}]
    """
    itens = [i for i in itens if i.get('medicamento') or (i.get('descricao') or '').strip()]
    if not itens:
        raise ErroConsultorio('Inclua ao menos um medicamento na receita.')
    comuns = [i for i in itens if not (i.get('medicamento') and i['medicamento'].controlado)]
    especiais = [i for i in itens if i.get('medicamento') and i['medicamento'].controlado]
    docs = []
    with transaction.atomic():
        for tipo, grupo in (('receita', comuns), ('receita_especial', especiais)):
            if not grupo:
                continue
            doc = _documento(a, tipo, conteudo=orientacoes.strip() if tipo == 'receita' or not comuns else '')
            for n, i in enumerate(grupo):
                ItemPrescricao.objects.create(
                    documento=doc, medicamento=i.get('medicamento'), ordem=n,
                    descricao='' if i.get('medicamento') else i['descricao'].strip()[:200],
                    quantidade=(i.get('quantidade') or '').strip()[:60],
                    posologia=(i.get('posologia') or '').strip()[:300])
            docs.append(doc)
    return docs


def atestado(a, dias, inicio=None, cid='', incluir_cid=False, texto='', modelo=None):
    """Atestado de afastamento. O CID só sai no documento com a autorização do paciente (CFM)."""
    if not dias or dias < 1:
        raise ErroConsultorio('Informe os dias de afastamento.')
    if incluir_cid and not cid:
        raise ErroConsultorio('Informe o CID ou desmarque a autorização do paciente.')
    inicio = inicio or timezone.localdate()
    cid = cid if incluir_cid else ''
    doc = _documento(a, 'atestado', dias=dias, cid=cid)
    if not texto.strip():
        if modelo is not None:
            texto = modelo.conteudo
        else:
            p = a.paciente
            ident = f', CPF {p.cpf},' if p.cpf else ''
            fim = inicio + timedelta(days=dias - 1)
            periodo = (f'no dia {_fmt_data(inicio)}' if dias == 1
                       else f'de {_fmt_data(inicio)} a {_fmt_data(fim)}')
            texto = (f'Atesto, para os devidos fins, que {p.nome}{ident} foi atendido(a) nesta data e necessita '
                     f'de {dias} dia(s) de afastamento de suas atividades, {periodo}.')
    doc.conteudo = doc.preencher(texto)  # o CID autorizado sai no rodapé do documento (campo cid)
    doc.save(update_fields=['conteudo'])
    return doc


def declaracao(a, acompanhante=''):
    """Declaração de comparecimento com o horário da consulta (ou da abertura do atendimento até agora)."""
    ag = a.agendamento
    ini = timezone.localtime(ag.inicio if ag else a.data)
    fim = timezone.localtime(max(timezone.now(), ag.fim) if ag and ag.fim else timezone.now())
    p = a.paciente
    ident = f', CPF {p.cpf},' if p.cpf else ''
    texto = (f'Declaro, para os devidos fins, que {p.nome}{ident} esteve nesta clínica em atendimento '
             f'no dia {_fmt_data(ini)}, das {ini:%H:%M} às {fim:%H:%M}.')
    if acompanhante.strip():
        texto += f'\n\nAcompanhante: {acompanhante.strip()}.'
    return _documento(a, 'declaracao', conteudo=texto)


def pedido_exames(a, exames, outros='', indicacao='', cid=''):
    nomes = [e.strip() for e in exames if e.strip()]
    nomes += [linha.strip(' -•\t') for linha in outros.splitlines() if linha.strip(' -•\t')]
    if not nomes:
        raise ErroConsultorio('Selecione ou digite ao menos um exame.')
    linhas = [f'{n}. {nome}' for n, nome in enumerate(nomes, 1)]
    texto = 'Solicito:\n' + '\n'.join(linhas)
    if indicacao.strip():
        texto += f'\n\nIndicação clínica: {indicacao.strip()}'
    doc = _documento(a, 'exames', conteudo=texto, cid=cid[:20])
    lista = '\n'.join(nomes)
    a.exames_solicitados = f'{a.exames_solicitados}\n{lista}'.strip() if a.exames_solicitados else lista
    a.save(update_fields=['exames_solicitados', 'atualizado_em'])
    return doc


def encaminhamento(a, destino, motivo, prioridade='eletivo', cid=''):
    if not destino.strip():
        raise ErroConsultorio('Informe a especialidade ou o profissional de destino.')
    if not motivo.strip():
        raise ErroConsultorio('Informe o motivo / resumo clínico do encaminhamento.')
    p = a.paciente
    texto = (f'Ao(À) {destino.strip()},\n\nEncaminho o(a) paciente {p.nome}'
             f'{", " + str(p.idade) + " anos" if p.idade is not None else ""}, para avaliação e conduta.\n\n'
             f'Motivo / resumo clínico: {motivo.strip()}')
    if prioridade == 'urgente':
        texto += '\n\nPRIORIDADE: URGENTE.'
    texto += '\n\nAgradeço a atenção e coloco-me à disposição.'
    return _documento(a, 'encaminhamento', titulo=f'Encaminhamento - {destino.strip()}'[:150], conteudo=texto,
                      cid=cid[:20])


TIPOS_LIVRES = ('laudo', 'orientacoes', 'outro')


def documento_livre(a, tipo, texto, titulo='', modelo=None):
    if tipo not in TIPOS_LIVRES:
        raise ErroConsultorio('Tipo de documento inválido.')
    if not texto.strip() and modelo is not None:
        texto = modelo.conteudo
        titulo = titulo or modelo.nome
    if not texto.strip():
        raise ErroConsultorio('Escreva o texto do documento ou escolha um modelo.')
    doc = _documento(a, tipo, titulo=titulo.strip()[:150])
    doc.conteudo = doc.preencher(texto)
    doc.save(update_fields=['conteudo'])
    return doc


def excluir_documento(doc):
    a = doc.atendimento
    if a is None or a.finalizado:
        raise ErroConsultorio('Só é possível excluir documentos de um atendimento em andamento.')
    if doc.tipo.startswith('receita') and doc.dispensacoes.exists():
        raise ErroConsultorio('Receita já dispensada pela farmácia: não pode ser excluída.')
    doc.delete()


def modelos_documento(clinica):
    por_tipo = {}
    for m in ModeloDocumento.objects.filter(clinica=clinica, ativo=True):
        por_tipo.setdefault(m.tipo, []).append(m)
    return por_tipo
