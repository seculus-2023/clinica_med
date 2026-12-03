"""Prescrição de internação: aprazamento dos horários e checagem da enfermagem."""
import re
from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from .models import Dose, Internacao, ItemPrescrito, Prescricao
from .services import ErroInternacao

JANELA_ANTECIPACAO = timedelta(minutes=60)   # pode checar até 1h antes do horário
JANELA_DESFAZER = timedelta(minutes=60)      # quem checou pode desfazer em até 1h
HORAS_VALIDADE = (1, 48)


def ler_horarios(txt):
    """'08:00, 14h, 20' -> [time(8), time(14), time(20)] (ordenados, sem repetição)."""
    vistos = set()
    for h, m in re.findall(r'(\d{1,2})\s*(?::|h)?\s*(\d{2})?', txt or ''):
        h, m = int(h), int(m or 0)
        if h == 24 and m == 0:
            h = 0
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ErroInternacao(f'Horário inválido: {txt}')
        vistos.add(time(h, m))
    return sorted(vistos)


def _local(dt):
    return timezone.localtime(dt)


def _em(data, hora):
    return timezone.make_aware(datetime.combine(data, hora))


def _proximo(inicio, hora):
    """Próxima ocorrência de 'hora' a partir de 'inicio' (inclusive)."""
    dt = _em(_local(inicio).date(), hora)
    return dt if dt >= inicio else _em(_local(inicio).date() + timedelta(days=1), hora)


def aprazar(item, inicio, fim):
    """Horários a checar do item dentro da validade [inicio, fim)."""
    f = item.frequencia
    if f in ('sn', 'continuo'):
        return []
    if f == 'unica':
        return [_proximo(inicio, item.primeiro_horario) if item.primeiro_horario else inicio]
    if f == 'horarios':
        horas = ler_horarios(item.horarios)
        res, dia = [], _local(inicio).date()
        while dia <= _local(fim).date():
            res += [dt for dt in (_em(dia, h) for h in horas) if inicio <= dt < fim]
            dia += timedelta(days=1)
        return res
    passo = timedelta(hours=item.intervalo_horas)
    if item.primeiro_horario:
        atual = _proximo(inicio, item.primeiro_horario)
        # o 1º horário é a referência do aprazamento: volta de N em N horas enquanto couber na validade
        # (ex.: 6/6h, 1º horário 12h: início 07h -> 12h, 18h, 00h, 06h; início 05h -> 06h, 12h, 18h, 00h)
        while atual - passo >= inicio:
            atual -= passo
    else:
        loc = _local(inicio)
        atual = inicio if (loc.minute, loc.second, loc.microsecond) == (0, 0, 0) else \
            _em(loc.date(), time(loc.hour)) + timedelta(hours=1)
    res = []
    while atual < fim:
        res.append(atual)
        atual += passo
    return res


def _validar_itens(itens):
    validos = []
    for n, d in enumerate(itens, 1):
        nome = (d.get('descricao') or '').strip() or (str(d['medicamento']) if d.get('medicamento') else '')
        if not nome:
            continue
        tipo, freq = d.get('tipo') or 'medicamento', d.get('frequencia') or 'h8'
        if tipo not in dict(ItemPrescrito.TIPOS) or freq not in dict(ItemPrescrito.FREQUENCIAS):
            raise ErroInternacao(f'Item {n} ({nome}): tipo ou frequência inválidos.')
        if tipo in ('medicamento', 'solucao') and not (d.get('dose') or '').strip():
            raise ErroInternacao(f'Item {n} ({nome}): informe a dose.')
        if tipo in ('medicamento', 'solucao') and not d.get('via'):
            raise ErroInternacao(f'Item {n} ({nome}): informe a via.')
        if d.get('via') and d['via'] not in dict(ItemPrescrito.VIAS):
            raise ErroInternacao(f'Item {n} ({nome}): via inválida.')
        if freq == 'horarios' and not ler_horarios(d.get('horarios')):
            raise ErroInternacao(f'Item {n} ({nome}): informe os horários (ex.: 08:00, 20:00).')
        validos.append({**d, 'tipo': tipo, 'frequencia': freq, 'nome': nome})
    if not validos:
        raise ErroInternacao('Inclua ao menos um item na prescrição.')
    return validos


def prescrever(internacao, medico, usuario, itens, observacoes='', inicio=None, horas=24):
    """Emite a prescrição, substitui a anterior (os horários dela a partir do início desta são suspensos)
    e gera o aprazamento."""
    agora = timezone.now()
    inicio = inicio or agora
    if not (HORAS_VALIDADE[0] <= horas <= HORAS_VALIDADE[1]):
        raise ErroInternacao('A validade deve ser de 1 a 48 horas.')
    if inicio < agora - timedelta(hours=1) or inicio > agora + timedelta(hours=24):
        raise ErroInternacao('O início da validade deve estar entre 1 hora atrás e as próximas 24 horas.')
    itens = _validar_itens(itens)
    with transaction.atomic():
        i = Internacao.objects.select_for_update().get(pk=internacao.pk)
        if not i.ativa:
            raise ErroInternacao('A internação está encerrada.')
        inicio = max(inicio, i.data_admissao)
        for ant in i.prescricoes.filter(status='ativa'):
            ant.status, ant.encerrada_em = 'substituida', inicio
            ant.save(update_fields=['status', 'encerrada_em', 'atualizado_em'])
            Dose.objects.filter(item__prescricao=ant, status='pendente', horario__gte=inicio).update(
                status='suspenso', observacao='Prescrição substituída')
        p = Prescricao.objects.create(clinica=i.clinica, internacao=i, medico=medico, inicio=inicio,
                                      fim=inicio + timedelta(hours=horas), observacoes=observacoes.strip(),
                                      usuario=usuario)
        for n, d in enumerate(itens):
            it = ItemPrescrito.objects.create(
                prescricao=p, ordem=n, tipo=d['tipo'], medicamento=d.get('medicamento'),
                descricao='' if d.get('medicamento') else d['nome'][:200], dose=(d.get('dose') or '').strip()[:80],
                via=d.get('via') or '', frequencia=d['frequencia'], primeiro_horario=d.get('primeiro_horario'),
                horarios=(d.get('horarios') or '').strip()[:120], observacao=(d.get('observacao') or '').strip()[:250])
            Dose.objects.bulk_create([Dose(clinica=i.clinica, item=it, internacao=i, horario=h)
                                      for h in aprazar(it, p.inicio, p.fim)])
    return p


def itens_para_renovar(prescricao):
    """Itens não suspensos da prescrição, no formato do formulário (para renovar/copiar)."""
    if prescricao is None:
        return []
    return [{'tipo': it.tipo, 'med_id': it.medicamento_id or '', 'texto': it.nome, 'dose': it.dose, 'via': it.via,
             'frequencia': it.frequencia, 'primeiro_horario': it.primeiro_horario.strftime('%H:%M')
             if it.primeiro_horario else '', 'horarios': it.horarios, 'observacao': it.observacao}
            for it in prescricao.itens.select_related('medicamento') if not it.suspenso]


def suspender_item(item, usuario, motivo):
    if item.suspenso:
        raise ErroInternacao('Item já suspenso.')
    if item.prescricao.status != 'ativa':
        raise ErroInternacao('Esta prescrição não está mais ativa.')
    if not motivo.strip():
        raise ErroInternacao('Informe o motivo da suspensão.')
    with transaction.atomic():
        item.suspenso_em, item.suspenso_por, item.motivo_suspensao = timezone.now(), usuario, motivo.strip()[:200]
        item.save(update_fields=['suspenso_em', 'suspenso_por', 'motivo_suspensao'])
        item.doses.filter(status='pendente').update(status='suspenso', observacao=f'Suspenso: {motivo.strip()}'[:250])
    return item


def checar(dose, usuario, status, motivo='', observacao='', quando=None):
    agora = timezone.now()
    quando = quando or agora
    if status not in ('administrado', 'nao_administrado'):
        raise ErroInternacao('Situação inválida.')
    if status == 'nao_administrado' and motivo not in dict(Dose.MOTIVOS):
        raise ErroInternacao('Informe o motivo de não ter administrado.')
    if quando > agora + timedelta(minutes=5):
        raise ErroInternacao('A hora da checagem não pode estar no futuro.')
    with transaction.atomic():
        dose = Dose.objects.select_for_update().select_related('internacao', 'item').get(pk=dose.pk)
        if dose.status != 'pendente':
            raise ErroInternacao(f'Este horário já está "{dose.get_status_display().lower()}".')
        if not dose.internacao.ativa:
            raise ErroInternacao('A internação está encerrada.')
        if dose.horario > agora + JANELA_ANTECIPACAO:
            raise ErroInternacao(f'Ainda não é o horário ({_local(dose.horario):%d/%m %H:%M}).')
        dose.status, dose.realizado_em, dose.usuario = status, quando, usuario
        dose.motivo = motivo if status == 'nao_administrado' else ''
        dose.observacao = observacao.strip()[:250]
        dose.save(update_fields=['status', 'realizado_em', 'usuario', 'motivo', 'observacao', 'atualizado_em'])
    return dose


def desfazer(dose, usuario):
    """Desfaz a checagem (engano): só quem checou, em até 1 hora."""
    with transaction.atomic():
        dose = Dose.objects.select_for_update().get(pk=dose.pk)
        if dose.status not in ('administrado', 'nao_administrado'):
            raise ErroInternacao('Este horário não foi checado.')
        if dose.usuario_id != usuario.pk or timezone.now() - dose.atualizado_em > JANELA_DESFAZER:
            raise ErroInternacao('Só quem checou pode desfazer, em até 1 hora.')
        if dose.extra:
            dose.delete()
            return None
        dose.status, dose.realizado_em, dose.usuario, dose.motivo, dose.observacao = 'pendente', None, None, '', ''
        dose.save(update_fields=['status', 'realizado_em', 'usuario', 'motivo', 'observacao', 'atualizado_em'])
    return dose


def registrar_sn(item, usuario, observacao='', quando=None):
    """Administração de um item 'se necessário' (gera a dose já checada)."""
    agora = timezone.now()
    quando = quando or agora
    p = item.prescricao
    if item.frequencia != 'sn':
        raise ErroInternacao('Só itens "se necessário" são registrados avulsos.')
    if item.suspenso:
        raise ErroInternacao('Item suspenso.')
    if not p.internacao.ativa or p.status != 'ativa' or not (p.inicio <= quando < p.fim):
        raise ErroInternacao('A prescrição deste item não está vigente.')
    if quando > agora + timedelta(minutes=5):
        raise ErroInternacao('A hora não pode estar no futuro.')
    return Dose.objects.create(clinica=p.clinica, item=item, internacao=p.internacao, horario=quando,
                               status='administrado', realizado_em=quando, usuario=usuario, extra=True,
                               observacao=observacao.strip()[:250])


def encerrar(internacao, quando):
    """Na saída do paciente: encerra as prescrições e suspende os horários seguintes."""
    for p in internacao.prescricoes.filter(status='ativa'):
        p.status, p.encerrada_em = 'encerrada', quando
        p.save(update_fields=['status', 'encerrada_em', 'atualizado_em'])
    Dose.objects.filter(internacao=internacao, status='pendente', horario__gte=quando).update(
        status='suspenso', observacao='Saída do paciente')


def vigente(internacao):
    return internacao.prescricoes.filter(status='ativa').first()


def avisos_seguranca(paciente, itens):
    """Alergias e interações (mesmas regras da receita do consultório)."""
    from cadastros.interacoes import itens_em_uso, verificar, verificar_alergias
    lista = [(it.nome, f'{it.nome} {it.medicamento.principio_ativo if it.medicamento else ""}') for it in itens
             if it.tipo in ('medicamento', 'solucao')]
    if not lista:
        return [], []
    _, conflitos = verificar_alergias(paciente, lista)
    alergias = [f'ALERGIA: {c["item"]} pode conflitar com a alergia registrada ({c["alergia"]}).' for c in conflitos]
    interacoes = [f'Interação {a["gravidade_txt"].upper()}: {a["a"]} × {a["b"]} — {a["efeito"]}'
                  for a in verificar(lista + itens_em_uso(paciente))
                  if not (a['a'].endswith('(uso contínuo)') and a['b'].endswith('(uso contínuo)'))]
    return alergias, interacoes
