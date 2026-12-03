"""Regras da internação: ocupação de leitos, admissão, transferência, alta e indicadores hospitalares."""
from datetime import datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from .models import Internacao, Leito, Movimentacao, Unidade


class ErroInternacao(Exception):
    pass


def proximo_numero(clinica):
    return (Internacao.objects.filter(clinica=clinica).aggregate(n=Max('numero'))['n'] or 0) + 1


def _travar_leito(leito):
    return Leito.objects.select_for_update().get(pk=leito.pk)


def _mudar_status(leito, status, motivo='', paciente=None):
    leito.status, leito.status_motivo, leito.status_desde = status, motivo[:200], timezone.now()
    leito.reservado_para = paciente if status == 'reservado' else None
    leito.save(update_fields=['status', 'status_motivo', 'status_desde', 'reservado_para', 'atualizado_em'])


def _validar_data(data, minimo, rotulo):
    if data > timezone.now() + timedelta(minutes=5):
        raise ErroInternacao(f'A data/hora {rotulo} não pode estar no futuro.')
    if minimo and data < minimo:
        raise ErroInternacao(f'A data/hora {rotulo} não pode ser anterior a '
                             f'{timezone.localtime(minimo):%d/%m/%Y %H:%M}.')


def _checar_leito(leito, paciente):
    if not leito.ativo:
        raise ErroInternacao(f'O leito {leito} está inativo.')
    if leito.status == 'reservado' and leito.reservado_para_id not in (None, paciente.pk):
        raise ErroInternacao(f'O leito {leito} está reservado para {leito.reservado_para}.')
    if leito.status not in ('livre', 'reservado'):
        raise ErroInternacao(f'O leito {leito} não está livre ({leito.get_status_display().lower()}).')
    if leito.sexo and paciente.sexo and paciente.sexo != leito.sexo:
        raise ErroInternacao(f'O leito {leito} é de uso {leito.get_sexo_display().lower()}.')


def internar(internacao, leito, usuario):
    """Grava a internação (instância ainda não salva, vinda do formulário) e ocupa o leito."""
    i = internacao
    _validar_data(i.data_admissao, None, 'da admissão')
    with transaction.atomic():
        leito = _travar_leito(leito)
        if Internacao.objects.filter(paciente=i.paciente, status='ativa').exists():
            raise ErroInternacao(f'{i.paciente} já está internado(a).')
        _checar_leito(leito, i.paciente)
        i.leito, i.criado_por, i.status = leito, usuario, 'ativa'
        i.numero = proximo_numero(i.clinica)
        try:
            with transaction.atomic():
                i.save()
        except IntegrityError:
            raise ErroInternacao('Não foi possível registrar: o paciente ou o leito acabaram de ser ocupados. '
                                 'Atualize a tela e tente de novo.')
        Movimentacao.objects.create(internacao=i, tipo='admissao', data=i.data_admissao, leito_destino=leito,
                                    usuario=usuario)
        _mudar_status(leito, 'ocupado')
    return i


def _ultima_data(i):
    return i.movimentacoes.aggregate(m=Max('data'))['m'] or i.data_admissao


def transferir(i, destino, usuario, motivo='', data=None, higienizar=True):
    """Transferência interna de leito. O leito de origem vai para higienização (ou fica livre)."""
    if not i.ativa:
        raise ErroInternacao('A internação já foi encerrada.')
    if destino.pk == i.leito_id:
        raise ErroInternacao('Escolha um leito diferente do atual.')
    data = data or timezone.now()
    _validar_data(data, _ultima_data(i), 'da transferência')
    with transaction.atomic():
        origem = _travar_leito(i.leito)
        destino = _travar_leito(destino)
        _checar_leito(destino, i.paciente)
        i.leito = destino
        i.save(update_fields=['leito', 'atualizado_em'])
        Movimentacao.objects.create(internacao=i, tipo='transferencia', data=data, leito_origem=origem,
                                    leito_destino=destino, motivo=motivo[:250], usuario=usuario)
        _mudar_status(origem, 'higienizacao' if higienizar else 'livre', f'Saída de {i.paciente}')
        _mudar_status(destino, 'ocupado')
    return i


def dar_alta(i, tipo_saida, usuario, data=None, resumo='', cid_saida=None, destino='', higienizar=True):
    if not i.ativa:
        raise ErroInternacao('A internação já foi encerrada.')
    if tipo_saida not in dict(Internacao.SAIDAS):
        raise ErroInternacao('Informe o tipo de saída.')
    if tipo_saida == 'transferencia' and not destino.strip():
        raise ErroInternacao('Informe o hospital de destino da transferência.')
    data = data or timezone.now()
    _validar_data(data, _ultima_data(i), 'da saída')
    with transaction.atomic():
        leito = _travar_leito(i.leito)
        i.status, i.data_saida, i.tipo_saida = 'encerrada', data, tipo_saida
        i.resumo_saida, i.cid_saida = resumo.strip(), cid_saida
        i.destino_transferencia = destino.strip()[:150] if tipo_saida == 'transferencia' else ''
        i.save(update_fields=['status', 'data_saida', 'tipo_saida', 'resumo_saida', 'cid_saida',
                              'destino_transferencia', 'atualizado_em'])
        Movimentacao.objects.create(internacao=i, tipo='alta', data=data, leito_origem=leito,
                                    motivo=i.get_tipo_saida_display(), usuario=usuario)
        from .prescricao import encerrar
        encerrar(i, data)
        _mudar_status(leito, 'higienizacao' if higienizar else 'livre', f'Saída de {i.paciente}')
    return i


# ------------------------------------------------------------------ situação do leito
def liberar(leito):
    with transaction.atomic():
        leito = _travar_leito(leito)
        if leito.status == 'ocupado':
            raise ErroInternacao('Leito ocupado: dê alta ou transfira o paciente primeiro.')
        _mudar_status(leito, 'livre')
    return leito


def bloquear(leito, status, motivo):
    if status not in Leito.INDISPONIVEIS:
        raise ErroInternacao('Situação inválida.')
    if not motivo.strip():
        raise ErroInternacao('Informe o motivo.')
    with transaction.atomic():
        leito = _travar_leito(leito)
        if leito.status == 'ocupado':
            raise ErroInternacao('Leito ocupado: transfira o paciente antes de bloquear.')
        _mudar_status(leito, status, motivo.strip())
    return leito


def reservar(leito, paciente, motivo=''):
    with transaction.atomic():
        leito = _travar_leito(leito)
        if leito.status != 'livre' or not leito.ativo:
            raise ErroInternacao('Só é possível reservar um leito livre.')
        if leito.sexo and paciente.sexo and paciente.sexo != leito.sexo:
            raise ErroInternacao(f'O leito {leito} é de uso {leito.get_sexo_display().lower()}.')
        _mudar_status(leito, 'reservado', motivo.strip(), paciente)
    return leito


# ------------------------------------------------------------------ mapa e indicadores
def mapa(clinica):
    """Unidades ativas com os leitos e o internado atual de cada um."""
    ativas = {i.leito_id: i for i in Internacao.objects.filter(clinica=clinica, status='ativa')
              .select_related('paciente', 'medico', 'operadora')}
    from django.db.models import Count
    from .models import Dose
    atrasos = dict(Dose.objects.filter(clinica=clinica, status='pendente', internacao__status='ativa',
                                       horario__lt=timezone.now() - timedelta(minutes=Dose.ATRASO_MIN))
                   .values_list('internacao').annotate(n=Count('id')))
    for i in ativas.values():
        i.atrasos = atrasos.get(i.pk, 0)
    unidades = []
    for u in Unidade.objects.filter(clinica=clinica, ativo=True).prefetch_related('leitos'):
        leitos = [lt for lt in u.leitos.all() if lt.ativo]
        for lt in leitos:
            lt.atual = ativas.get(lt.pk)
        unidades.append({'unidade': u, 'leitos': leitos, 'resumo': resumo_leitos(leitos)})
    return unidades


def resumo_leitos(leitos):
    r = {s: 0 for s, _ in Leito.STATUS}
    for lt in leitos:
        r[lt.status] += 1
    r['total'] = len(leitos)
    r['operacionais'] = r['total'] - sum(r[s] for s in Leito.INDISPONIVEIS)
    r['ocupacao'] = round(100 * r['ocupado'] / r['operacionais'], 1) if r['operacionais'] else 0
    return r


def _segmentos(internacoes):
    """Períodos de cada internação em cada leito: (internacao, leito, inicio, fim|None)."""
    for i in internacoes:
        movs = list(i.movimentacoes.all())
        for n, m in enumerate(movs):
            if m.tipo == 'alta':
                break
            prox = movs[n + 1] if n + 1 < len(movs) else None
            yield i, m.leito_destino, m.data, prox.data if prox else i.data_saida


def _pacientes_dia(inicio, fim, ini, ate):
    """Censo diário às 24h: o paciente conta no dia D se estava internado ao final de D."""
    primeiro = timezone.localdate(inicio)
    ultimo = (timezone.localdate(fim) - timedelta(days=1)) if fim else ate
    return max(0, (min(ultimo, ate) - max(primeiro, ini)).days + 1)


def indicadores(clinica, ini, fim):
    """Indicadores do período (datas inclusivas), no geral e por unidade.

    pacientes-dia: censo às 24h; leitos-dia: leitos operacionais hoje x dias do período;
    taxa de ocupação = pacientes-dia / leitos-dia; média de permanência = dias das saídas / saídas;
    mortalidade = óbitos / saídas; giro = saídas / leitos operacionais.
    """
    hoje = timezone.localdate()
    ate = min(fim, hoje)
    dias = max((ate - ini).days + 1, 0)
    unidades = list(Unidade.objects.filter(clinica=clinica, ativo=True))
    linhas = {u.pk: {'unidade': u, 'pacientes_dia': 0, 'leitos': 0, 'admissoes': 0, 'saidas': 0, 'obitos': 0,
                     'dias_saidas': 0} for u in unidades}
    total = {'unidade': None, 'pacientes_dia': 0, 'leitos': 0, 'admissoes': 0, 'saidas': 0, 'obitos': 0,
             'dias_saidas': 0}
    for lt in Leito.objects.filter(clinica=clinica, ativo=True, unidade__ativo=True).exclude(
            status__in=Leito.INDISPONIVEIS):
        linhas[lt.unidade_id]['leitos'] += 1
        total['leitos'] += 1

    inicio_dt = timezone.make_aware(datetime.combine(ini, time.min))
    fim_dt = timezone.make_aware(datetime.combine(fim + timedelta(days=1), time.min))
    qs = (Internacao.objects.filter(clinica=clinica, data_admissao__lt=fim_dt)
          .exclude(data_saida__lt=inicio_dt).prefetch_related('movimentacoes__leito_destino'))
    for i, leito, de, ate_seg in _segmentos(qs):
        n = _pacientes_dia(de, ate_seg, ini, ate) if dias else 0
        total['pacientes_dia'] += n
        if leito.unidade_id in linhas:
            linhas[leito.unidade_id]['pacientes_dia'] += n
    for i in qs:
        alvo = linhas.get(i.leito.unidade_id) if i.leito_id else None
        if inicio_dt <= i.data_admissao < fim_dt:
            primeira = i.movimentacoes.all()[0].leito_destino if i.movimentacoes.all() else i.leito
            total['admissoes'] += 1
            if primeira.unidade_id in linhas:
                linhas[primeira.unidade_id]['admissoes'] += 1
        if i.data_saida and inicio_dt <= i.data_saida < fim_dt:
            for d in (total, alvo):
                if d is None:
                    continue
                d['saidas'] += 1
                d['dias_saidas'] += i.dias
                d['obitos'] += int(i.obito)
    resultado = [_calcular(r, dias) for r in linhas.values()]
    return {'dias': dias, 'unidades': resultado, 'total': _calcular(total, dias)}


def _calcular(r, dias):
    r['leitos_dia'] = r['leitos'] * dias
    r['ocupacao'] = round(100 * r['pacientes_dia'] / r['leitos_dia'], 1) if r['leitos_dia'] else None
    r['permanencia'] = round(r['dias_saidas'] / r['saidas'], 1) if r['saidas'] else None
    r['mortalidade'] = round(100 * r['obitos'] / r['saidas'], 1) if r['saidas'] else None
    r['giro'] = round(r['saidas'] / r['leitos'], 2) if r['leitos'] else None
    return r
