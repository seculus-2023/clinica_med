"""Regras da escala de enfermagem: grade, conflitos, alertas, cópia do mês anterior, horas e plantão do dia."""
from collections import OrderedDict, defaultdict
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from .models import FAIXAS, Alocacao, Alteracao, Escala, Profissional, Setor, Turno

DESCANSO_MIN_H = 11      # interjornada mínima (CLT art. 66)
DIAS_SEGUIDOS_MAX = 6    # repouso semanal (CLT art. 67)
AUSENCIAS = dict(Alocacao.AUSENCIAS)
TURNOS_PADRAO = [('M', 'Manhã', time(7), time(13), 0), ('T', 'Tarde', time(13), time(19), 0),
                 ('D', 'Plantão diurno 12h', time(7), time(19), 60),
                 ('N', 'Plantão noturno 12h', time(19), time(7), 60)]


class ErroEscala(Exception):
    pass


def competencia_de(valor):
    """'2026-12' | date -> primeiro dia do mês; inválido -> mês atual."""
    if isinstance(valor, date):
        return valor.replace(day=1)
    try:
        ano, mes = map(int, str(valor).split('-')[:2])
        return date(ano, mes, 1)
    except (TypeError, ValueError):
        return timezone.localdate().replace(day=1)


def mes_seguinte(d, n=1):
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def garantir_turnos(clinica):
    if not Turno.objects.filter(clinica=clinica).exists():
        cores = ['#2563EB', '#D97706', '#0F7A68', '#4C1D95']
        for (sigla, nome, ini, fim, intervalo), cor in zip(TURNOS_PADRAO, cores):
            Turno.objects.create(clinica=clinica, sigla=sigla, nome=nome, inicio=ini, fim=fim,
                                 intervalo_min=intervalo, cor=cor)


def turnos(clinica):
    garantir_turnos(clinica)
    return list(Turno.objects.filter(clinica=clinica, ativo=True))


def obter_escala(setor, competencia, usuario=None):
    escala, _ = Escala.objects.get_or_create(clinica=setor.clinica, setor=setor, competencia=competencia,
                                             defaults={'criado_por': usuario})
    return escala


# ------------------------------------------------------------------ grade
def linhas(escala, incluir_lotados=True):
    """Profissionais da grade (lançados + lotados no setor), enfermeiros primeiro, com {dia: Alocacao}."""
    alocs = escala.alocacoes.select_related('turno', 'profissional')
    por_prof = defaultdict(dict)
    profs = {}
    for a in alocs:
        por_prof[a.profissional_id][a.data.day] = a
        profs[a.profissional_id] = a.profissional
    if incluir_lotados:
        for p in Profissional.objects.filter(clinica=escala.clinica, setor=escala.setor, ativo=True):
            profs.setdefault(p.pk, p)
    ordem = {'enfermeiro': 0, 'tecnico': 1, 'auxiliar': 2, 'outro': 3}
    return [{'p': p, 'dias': por_prof.get(p.pk, {})}
            for p in sorted(profs.values(), key=lambda p: (ordem.get(p.categoria, 9), p.nome))]


def _conflito(prof, inicio, fim, ignorar_escala):
    """Outro turno do profissional (em outra escala) que se sobrepõe ao período."""
    perto = (Alocacao.objects.filter(profissional=prof, turno__isnull=False,
                                     data__range=(inicio.date() - timedelta(days=1), fim.date()))
             .exclude(escala=ignorar_escala).select_related('turno', 'escala__setor'))
    for a in perto:
        a_ini, a_fim = a.periodo()
        if a_ini < fim and inicio < a_fim:
            return a
    return None


def salvar_grade(escala, celulas, usuario, motivo=''):
    """celulas: {(profissional_id, dia): código} com todas as células da grade ('' = vazio).
    Retorna o número de células alteradas. Erros de código ou conflito com outro setor impedem a gravação."""
    clinica = escala.clinica
    por_sigla = {t.sigla.upper(): t for t in Turno.objects.filter(clinica=clinica)}
    profs = {p.pk: p for p in Profissional.objects.filter(clinica=clinica, pk__in={k[0] for k in celulas})}
    ultimo = len(escala.dias)
    existentes = {(a.profissional_id, a.data.day): a for a in escala.alocacoes.select_related('turno')}
    erros, mudancas = [], []
    for (pid, dia), codigo in sorted(celulas.items()):
        codigo = (codigo or '').strip().upper()
        if pid not in profs or not 1 <= dia <= ultimo:
            continue
        atual = existentes.get((pid, dia))
        if (atual.codigo if atual else '') == codigo:
            continue
        turno = por_sigla.get(codigo)
        if codigo and turno is None and codigo not in AUSENCIAS:
            erros.append(f'Código "{codigo}" desconhecido ({profs[pid]}, dia {dia}).')
            continue
        d = escala.competencia.replace(day=dia)
        if turno is not None:
            ini, fim = turno.periodo(d)
            outro = _conflito(profs[pid], ini, fim, escala)
            if outro:
                erros.append(f'{profs[pid]} já está escalado em {outro.escala.setor} no dia {outro.data:%d/%m} '
                             f'({outro.turno.sigla} {outro.turno.inicio:%H:%M}-{outro.turno.fim:%H:%M}).')
                continue
        mudancas.append((pid, d, atual, turno, codigo))
    if erros:
        raise ErroEscala(' '.join(erros[:8]) + (f' (+{len(erros) - 8})' if len(erros) > 8 else ''))
    with transaction.atomic():
        for pid, d, atual, turno, codigo in mudancas:
            antes = atual.codigo if atual else ''
            if not codigo:
                atual.delete()
            elif atual:
                atual.turno, atual.ausencia = turno, ('' if turno else codigo)
                atual.falta = atual.falta and turno is not None
                atual.save(update_fields=['turno', 'ausencia', 'falta'])
            else:
                Alocacao.objects.create(escala=escala, profissional=profs[pid], data=d, turno=turno,
                                        ausencia='' if turno else codigo)
            if escala.publicada:
                Alteracao.objects.create(escala=escala, profissional=profs[pid], data=d, antes=antes, depois=codigo,
                                         motivo=motivo[:200], usuario=usuario)
    return len(mudancas)


def publicar(escala, usuario):
    if escala.publicada:
        raise ErroEscala('A escala já está publicada.')
    if not escala.alocacoes.exists():
        raise ErroEscala('A escala está vazia.')
    escala.status, escala.publicada_em, escala.publicada_por = 'publicada', timezone.now(), usuario
    escala.save(update_fields=['status', 'publicada_em', 'publicada_por', 'atualizado_em'])


def despublicar(escala):
    if not escala.publicada:
        raise ErroEscala('A escala não está publicada.')
    escala.status = 'rascunho'
    escala.save(update_fields=['status', 'atualizado_em'])


# ------------------------------------------------------------------ continuar o mês anterior
def _periodo_ciclo(seq):
    """Menor período p (2, 3, 4 ou 7) em que a sequência final se repete; senão 7 (mesmo dia da semana)."""
    for p in (2, 3, 4, 7):
        if len(seq) >= 2 * p and all(seq[-i] == seq[-i - p] for i in range(1, len(seq) - p + 1)):
            return p
    return 7


def continuar_mes_anterior(escala, usuario):
    """Preenche os dias vazios repetindo o ciclo de cada profissional nas últimas 2 semanas do mês anterior
    (12x36, 12x60, 6x1...). Ausências como férias e licença não são copiadas."""
    anterior = Escala.objects.filter(setor=escala.setor, competencia=mes_seguinte(escala.competencia, -1)).first()
    if anterior is None or not anterior.alocacoes.exists():
        raise ErroEscala('Não há escala do mês anterior para este setor.')
    dias_ant = anterior.dias[-14:]
    celulas = {}
    for ln in linhas(anterior, incluir_lotados=False):
        p = ln['p']
        if not p.ativo:
            continue
        seq = []
        for d in dias_ant:
            a = ln['dias'].get(d.day)
            cod = a.codigo if a else ''
            seq.append('' if cod in ('FE', 'LI', 'CU') else cod)
        if not any(seq):
            continue
        periodo = _periodo_ciclo(seq)
        atuais = {a.data.day for a in escala.alocacoes.filter(profissional=p)}
        for i, d in enumerate(escala.dias):
            if d.day in atuais:
                continue
            cod = seq[len(seq) - periodo + (i % periodo)]
            if cod:
                celulas[(p.pk, d.day)] = cod
    return salvar_grade(escala, celulas, usuario, 'Continuação do mês anterior') if celulas else 0


# ------------------------------------------------------------------ alertas
def cobertura(escala, alocs=None):
    """{dia: {faixa: [enfermeiros, técnicos/auxiliares]}} sem contar faltas."""
    alocs = alocs if alocs is not None else escala.alocacoes.select_related('turno', 'profissional')
    res = {d.day: {f: [0, 0] for f, *_ in FAIXAS} for d in escala.dias}
    for a in alocs:
        if not a.turno_id or a.falta or a.profissional.nivel is None:
            continue
        for f in a.turno.faixas():
            res[a.data.day][f][0 if a.profissional.nivel == 'enf' else 1] += 1
    return res


def alertas(escala):
    """Avisos da escala: equipe abaixo do mínimo, descanso curto, dias seguidos sem folga e carga horária."""
    setor = escala.setor
    alocs = list(escala.alocacoes.select_related('turno', 'profissional'))
    avisos = []
    nomes = dict((f, n) for f, n, *_ in FAIXAS)
    falta_equipe = []
    for dia, faixas in cobertura(escala, alocs).items():
        for f, (enf, tec) in faixas.items():
            m_enf, m_tec = setor.minimo(f)
            if enf < m_enf or tec < m_tec:
                falta_equipe.append(f'{dia:02d} {nomes[f].lower()} ({enf}/{m_enf} enf., {tec}/{m_tec} téc.)')
    if falta_equipe:
        avisos.append('Equipe abaixo do mínimo: ' + '; '.join(falta_equipe[:12])
                      + (f' e mais {len(falta_equipe) - 12}' if len(falta_equipe) > 12 else '') + '.')
    # descanso, dias seguidos e horas olham todas as escalas do profissional no mês (e vizinhança)
    profs = {a.profissional_id: a.profissional for a in alocs}
    ini_mes, fim_mes = escala.dias[0], escala.dias[-1]
    todos = defaultdict(list)
    for a in (Alocacao.objects.filter(profissional__in=profs, data__range=(ini_mes - timedelta(days=7), fim_mes))
              .select_related('turno', 'escala__setor')):
        todos[a.profissional_id].append(a)
    for pid, lista in todos.items():
        p = profs[pid]
        turnos_ = sorted((a for a in lista if a.turno_id and not a.falta), key=lambda a: a.periodo()[0])
        for x, y in zip(turnos_, turnos_[1:]):
            descanso = (y.periodo()[0] - x.periodo()[1]).total_seconds() / 3600
            if descanso < DESCANSO_MIN_H and y.data >= ini_mes:
                avisos.append(f'{p}: descanso de {descanso:.0f}h entre {x.data:%d/%m} ({x.codigo}) e '
                              f'{y.data:%d/%m} ({y.codigo}); o mínimo é {DESCANSO_MIN_H}h.')
        dias_trab = sorted({a.data for a in turnos_})
        seguidos, maior, fim_seq = 1, 1, None
        for x, y in zip(dias_trab, dias_trab[1:]):
            seguidos = seguidos + 1 if (y - x).days == 1 else 1
            if seguidos > maior:
                maior, fim_seq = seguidos, y
        if maior > DIAS_SEGUIDOS_MAX and fim_seq and fim_seq >= ini_mes:
            avisos.append(f'{p}: {maior} dias seguidos de trabalho até {fim_seq:%d/%m}, sem folga.')
        horas = sum(a.turno.horas for a in turnos_ if a.data >= ini_mes)
        if horas > p.carga_mensal:
            avisos.append(f'{p}: {horas:.0f}h no mês em todos os setores, {horas - p.carga_mensal:.0f}h acima da '
                          f'carga de {p.carga_mensal}h.')
    return avisos


# ------------------------------------------------------------------ horas do mês
def horas_mes(clinica, competencia, so_publicadas=False):
    """Por profissional: horas e horas noturnas escaladas, plantões, faltas, ausências e saldo da carga."""
    fim = mes_seguinte(competencia) - timedelta(days=1)
    res = OrderedDict()
    alocs = (Alocacao.objects.filter(escala__clinica=clinica, data__range=(competencia, fim))
             .select_related('turno', 'profissional', 'escala__setor').order_by('profissional__nome', 'data'))
    if so_publicadas:
        alocs = alocs.filter(escala__status='publicada')
    for a in alocs:
        r = res.setdefault(a.profissional_id, {'p': a.profissional, 'horas': 0, 'noturnas': 0, 'plantoes': 0,
                                               'faltas': 0, 'ausencias': defaultdict(int), 'setores': set()})
        r['setores'].add(a.escala.setor.nome)
        if a.turno_id:
            if a.falta:
                r['faltas'] += 1
            else:
                r['plantoes'] += 1
                r['horas'] += a.turno.horas
                r['noturnas'] += a.turno.minutos_noturnos() / 60
        else:
            r['ausencias'][a.get_ausencia_display()] += 1
    for r in res.values():
        r['saldo'] = r['horas'] - r['p'].carga_mensal
        r['setores'] = ', '.join(sorted(r['setores']))
        r['ausencias'] = ', '.join(f'{n} {k.lower()}' for k, n in sorted(r['ausencias'].items()))
    return list(res.values())


# ------------------------------------------------------------------ plantão do dia
def plantao(clinica, dia, so_publicadas=True):
    """Turnos que começam no dia, por setor, com quem está em serviço agora."""
    agora = timezone.now()
    qs = (Alocacao.objects.filter(escala__clinica=clinica, data=dia, turno__isnull=False)
          .select_related('turno', 'profissional', 'escala__setor').order_by('turno__inicio', 'profissional__nome'))
    if so_publicadas:
        qs = qs.filter(escala__status='publicada')
    setores = OrderedDict()
    for a in sorted(qs, key=lambda a: (a.escala.setor.ordem, a.escala.setor.nome)):
        ini, fim = a.periodo()
        a.agora = ini <= agora < fim and not a.falta
        s = setores.setdefault(a.escala.setor, OrderedDict())
        s.setdefault(a.turno, []).append(a)
    return setores


def em_servico(clinica, setores=None):
    """Alocações (escalas publicadas, sem falta) em serviço neste momento."""
    agora = timezone.now()
    hoje = timezone.localdate(agora)
    qs = (Alocacao.objects.filter(escala__clinica=clinica, escala__status='publicada', turno__isnull=False,
                                  falta=False, data__range=(hoje - timedelta(days=1), hoje))
          .select_related('turno', 'profissional', 'escala__setor'))
    if setores is not None:
        qs = qs.filter(escala__setor__in=setores)
    res = []
    for a in qs:
        ini, fim = a.periodo()
        if ini <= agora < fim:
            res.append(a)
    return sorted(res, key=lambda a: (a.profissional.categoria != 'enfermeiro', a.profissional.nome))


def marcar_falta(alocacao, usuario, falta=True, motivo=''):
    if not alocacao.turno_id:
        raise ErroEscala('Só um turno pode ter falta registrada.')
    if alocacao.falta == falta:
        return alocacao
    alocacao.falta = falta
    alocacao.observacao = motivo.strip()[:200] if falta else ''
    alocacao.save(update_fields=['falta', 'observacao'])
    Alteracao.objects.create(escala=alocacao.escala, profissional=alocacao.profissional, data=alocacao.data,
                             antes=alocacao.codigo + ('' if falta else ' (falta)'),
                             depois=alocacao.codigo + (' (falta)' if falta else ''),
                             motivo=motivo[:200] or ('Falta registrada' if falta else 'Falta desfeita'), usuario=usuario)
    return alocacao


def cobrir(alocacao, substituto, usuario):
    """Escala outro profissional no mesmo turno (cobertura de falta). Uma folga do substituto vira o turno."""
    escala, d, turno = alocacao.escala, alocacao.data, alocacao.turno
    if substituto.pk == alocacao.profissional_id:
        raise ErroEscala('Escolha outro profissional para cobrir.')
    atual = Alocacao.objects.filter(escala=escala, profissional=substituto, data=d).first()
    if atual and atual.ausencia != 'FO':
        raise ErroEscala(f'{substituto} já tem {atual.codigo} neste dia nesta escala.')
    ini, fim = turno.periodo(d)
    outro = _conflito(substituto, ini, fim, escala)
    if outro:
        raise ErroEscala(f'{substituto} já está escalado em {outro.escala.setor} nesse horário.')
    with transaction.atomic():
        if atual:
            atual.turno, atual.ausencia, atual.cobertura = turno, '', True
            atual.observacao = f'Cobertura de {alocacao.profissional}'[:200]
            atual.save()
        else:
            Alocacao.objects.create(escala=escala, profissional=substituto, data=d, turno=turno, cobertura=True,
                                    observacao=f'Cobertura de {alocacao.profissional}'[:200])
        Alteracao.objects.create(escala=escala, profissional=substituto, data=d, antes='FO' if atual else '',
                                 depois=turno.sigla, motivo=f'Cobertura de {alocacao.profissional}'[:200],
                                 usuario=usuario)


def minha_escala(usuario, clinica, inicio, dias=45):
    prof = Profissional.objects.filter(clinica=clinica, usuario=usuario).first()
    if prof is None:
        return None, []
    alocs = (Alocacao.objects.filter(profissional=prof, escala__status='publicada',
                                     data__range=(inicio, inicio + timedelta(days=dias)))
             .select_related('turno', 'escala__setor').order_by('data', 'turno__inicio'))
    return prof, list(alocs)
