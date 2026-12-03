"""Regras da escala de enfermagem: grade, conflitos, alertas, cópia do mês anterior, horas e plantão do dia."""
from collections import OrderedDict, defaultdict
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import FAIXAS, Alocacao, Alteracao, Escala, Profissional, Setor, Troca, Turno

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


# ------------------------------------------------------------------ troca de plantão
def _coordenadores(clinica):
    from contas.models import Vinculo
    return [v.usuario for v in Vinculo.objects.filter(clinica=clinica, ativo=True).select_related('usuario', 'perfil')
            if (v.perfil.permissoes or {}).get('escala') == 'editar' and v.usuario.is_active]


def _avisar(clinica, usuarios, titulo, mensagem, link, criado_por=None):
    from contas.models import Lembrete
    for u in {u.pk: u for u in usuarios if u is not None}.values():
        Lembrete.objects.create(clinica=clinica, usuario=u, titulo=titulo[:150], mensagem=mensagem, link=link[:250],
                                origem='escala', criado_por=criado_por)


def _link(nome):
    from django.urls import reverse
    return reverse(nome)


def _ocupado(prof, inicio, fim, ignorar):
    """Turno do profissional (em qualquer escala) que se sobrepõe ao período, fora as alocações ignoradas."""
    for a in (Alocacao.objects.filter(profissional=prof, turno__isnull=False,
                                      data__range=(inicio.date() - timedelta(days=1), fim.date()))
              .exclude(pk__in=ignorar).select_related('turno', 'escala__setor')):
        a_ini, a_fim = a.periodo()
        if a_ini < fim and inicio < a_fim:
            return a
    return None


def _destinos(t):
    """[(profissional, escala, dia, turno)] que a troca cria."""
    res = [(t.colega, t.escala, t.data, t.turno)]
    if t.permuta:
        res.append((t.solicitante, t.escala_colega, t.data_colega, t.turno_colega))
    return res


def _conferir_origem(alocacao, prof, escala, d, turno, quem):
    if (alocacao is None or alocacao.profissional_id != prof.pk or alocacao.escala_id != escala.pk
            or alocacao.data != d or alocacao.turno_id != turno.pk):
        raise ErroEscala(f'A escala mudou desde o pedido: o plantão de {quem} não está mais como foi pedido.')
    if alocacao.falta:
        raise ErroEscala(f'O plantão de {quem} tem falta registrada.')


def validar_troca(t):
    """Erros que impedem a troca (levanta ErroEscala) e avisos de descanso curto (retorna a lista)."""
    if t.alocacao_id:
        t.alocacao = Alocacao.objects.filter(pk=t.alocacao_id).first()
    _conferir_origem(t.alocacao, t.solicitante, t.escala, t.data, t.turno, t.solicitante)
    if t.permuta:
        if t.alocacao_colega_id:
            t.alocacao_colega = Alocacao.objects.filter(pk=t.alocacao_colega_id).first()
        _conferir_origem(t.alocacao_colega, t.colega, t.escala_colega, t.data_colega, t.turno_colega, t.colega)
    ignorar = [pk for pk in (t.alocacao_id, t.alocacao_colega_id) if pk]
    avisos = []
    for prof, escala, d, turno in _destinos(t):
        ja = Alocacao.objects.filter(escala=escala, profissional=prof, data=d).exclude(pk__in=ignorar).first()
        if ja and ja.ausencia != 'FO':
            raise ErroEscala(f'{prof} já tem {ja.get_ausencia_display().lower() if ja.ausencia else ja.codigo} '
                             f'em {d:%d/%m} nesta escala.')
        ini, fim = turno.periodo(d)
        outro = _ocupado(prof, ini, fim, ignorar)
        if outro:
            raise ErroEscala(f'{prof} já está escalado em {outro.escala.setor} em {outro.data:%d/%m} '
                             f'({outro.turno.sigla}), no mesmo horário.')
        perto = (Alocacao.objects.filter(profissional=prof, turno__isnull=False, falta=False,
                                         data__range=(d - timedelta(days=2), d + timedelta(days=2)))
                 .exclude(pk__in=ignorar).select_related('turno'))
        for a in perto:
            a_ini, a_fim = a.periodo()
            descanso = (ini - a_fim) if a_fim <= ini else (a_ini - fim)
            h = descanso.total_seconds() / 3600
            if 0 <= h < DESCANSO_MIN_H:
                avisos.append(f'{prof} ficará com descanso de {h:.0f}h entre {turno.sigla} de {d:%d/%m} e '
                              f'{a.turno.sigla} de {a.data:%d/%m}.')
    return avisos


def _plantao_futuro(alocacao, quem):
    if not alocacao.turno_id or alocacao.falta:
        raise ErroEscala(f'Escolha um plantão de {quem} (não uma folga ou ausência).')
    if not alocacao.escala.publicada:
        raise ErroEscala('Só plantões de escalas publicadas podem ser trocados.')
    if alocacao.periodo()[0] <= timezone.now():
        raise ErroEscala('O plantão já começou ou já passou.')


def pedir_troca(alocacao, colega, alocacao_colega=None, motivo='', usuario=None):
    prof = alocacao.profissional
    _plantao_futuro(alocacao, 'quem pede')
    if colega.pk == prof.pk or not colega.ativo or colega.clinica_id != prof.clinica_id:
        raise ErroEscala('Escolha um colega ativo da equipe.')
    if (prof.nivel or prof.categoria) != (colega.nivel or colega.categoria):
        raise ErroEscala('A troca só pode ser feita entre profissionais da mesma categoria (enfermeiro com '
                         'enfermeiro; técnico ou auxiliar com técnico ou auxiliar).')
    if colega.usuario_id is None:
        raise ErroEscala(f'{colega} não tem usuário no sistema para aceitar a troca. Fale com a coordenação.')
    if alocacao_colega is not None:
        if alocacao_colega.profissional_id != colega.pk:
            raise ErroEscala('O plantão escolhido não é do colega.')
        _plantao_futuro(alocacao_colega, 'do colega')
    abertas = Troca.objects.filter(status__in=Troca.ABERTAS)
    ids = [alocacao.pk] + ([alocacao_colega.pk] if alocacao_colega else [])
    if abertas.filter(Q(alocacao__in=ids) | Q(alocacao_colega__in=ids)).exists():
        raise ErroEscala('Já existe um pedido de troca em andamento para este plantão.')
    t = Troca(clinica=prof.clinica, solicitante=prof, colega=colega, alocacao=alocacao, escala=alocacao.escala,
              data=alocacao.data, turno=alocacao.turno, motivo=motivo.strip()[:300])
    if alocacao_colega is not None:
        t.alocacao_colega, t.escala_colega = alocacao_colega, alocacao_colega.escala
        t.data_colega, t.turno_colega = alocacao_colega.data, alocacao_colega.turno
    validar_troca(t)
    t.save()
    _avisar(t.clinica, [colega.usuario], f'Pedido de troca de plantão de {prof}', t.resumo(), _link('escala:minha'),
            usuario)
    return t


def responder_troca(t, usuario, aceitar, resposta=''):
    if t.status != 'colega':
        raise ErroEscala('Este pedido não está aguardando a sua resposta.')
    if t.colega.usuario_id != usuario.pk:
        raise ErroEscala('Só o colega convidado pode responder.')
    t.respondida_em = timezone.now()
    if aceitar:
        validar_troca(t)
        t.status = 'coordenacao'
        t.save(update_fields=['status', 'respondida_em', 'atualizado_em'])
        _avisar(t.clinica, _coordenadores(t.clinica), 'Troca de plantão para aprovar', t.resumo(),
                _link('escala:trocas'), usuario)
    else:
        t.status, t.resposta = 'recusada', f'Recusada por {t.colega}: {resposta}'.strip(': ')[:300]
        t.save(update_fields=['status', 'respondida_em', 'resposta', 'atualizado_em'])
        _avisar(t.clinica, [t.solicitante.usuario], f'{t.colega} recusou a troca de plantão', t.resumo(),
                _link('escala:minha'), usuario)
    return t


def cancelar_troca(t, usuario):
    if not t.aberta:
        raise ErroEscala('Só um pedido em andamento pode ser cancelado.')
    if t.solicitante.usuario_id != usuario.pk:
        raise ErroEscala('Só quem pediu pode cancelar.')
    t.status = 'cancelada'
    t.save(update_fields=['status', 'atualizado_em'])
    if t.respondida_em:
        _avisar(t.clinica, [t.colega.usuario], f'{t.solicitante} cancelou a troca de plantão', t.resumo(),
                _link('escala:minha'), usuario)
    return t


def _colocar(prof, escala, d, turno, obs, usuario, motivo):
    atual = Alocacao.objects.filter(escala=escala, profissional=prof, data=d).first()
    if atual:
        antes = atual.codigo
        atual.turno, atual.ausencia, atual.falta, atual.cobertura, atual.observacao = turno, '', False, False, obs
        atual.save()
    else:
        antes = ''
        Alocacao.objects.create(escala=escala, profissional=prof, data=d, turno=turno, observacao=obs)
    Alteracao.objects.create(escala=escala, profissional=prof, data=d, antes=antes, depois=turno.sigla,
                             motivo=motivo, usuario=usuario)


def _retirar(a, usuario, motivo):
    Alteracao.objects.create(escala=a.escala, profissional=a.profissional, data=a.data, antes=a.codigo, depois='',
                             motivo=motivo, usuario=usuario)
    a.delete()


def decidir_troca(t, usuario, aprovar, resposta=''):
    """Coordenação aprova (a escala é alterada e fica no histórico) ou recusa."""
    if t.status != 'coordenacao':
        raise ErroEscala('Este pedido não está aguardando a coordenação.')
    if not aprovar:
        t.status, t.resposta = 'recusada', resposta.strip()[:300] or 'Recusada pela coordenação.'
        t.decidida_em, t.decidida_por = timezone.now(), usuario
        t.save(update_fields=['status', 'resposta', 'decidida_em', 'decidida_por', 'atualizado_em'])
        _avisar(t.clinica, [t.solicitante.usuario, t.colega.usuario], 'Troca de plantão recusada pela coordenação',
                f'{t.resumo()}. {t.resposta}', _link('escala:minha'), usuario)
        return t
    with transaction.atomic():
        t = Troca.objects.select_for_update().get(pk=t.pk)
        if t.status != 'coordenacao':
            raise ErroEscala('Este pedido já foi decidido.')
        validar_troca(t)
        motivo = f'Troca de plantão #{t.pk} ({t.solicitante} ⇄ {t.colega})'[:200]
        _retirar(t.alocacao, usuario, motivo)
        if t.permuta:
            _retirar(t.alocacao_colega, usuario, motivo)
        _colocar(t.colega, t.escala, t.data, t.turno, f'Troca com {t.solicitante}'[:200], usuario, motivo)
        if t.permuta:
            _colocar(t.solicitante, t.escala_colega, t.data_colega, t.turno_colega, f'Troca com {t.colega}'[:200],
                     usuario, motivo)
        t.alocacao = t.alocacao_colega = None  # os plantões originais foram apagados
        t.status, t.resposta = 'aprovada', resposta.strip()[:300]
        t.decidida_em, t.decidida_por = timezone.now(), usuario
        t.save(update_fields=['alocacao', 'alocacao_colega', 'status', 'resposta', 'decidida_em', 'decidida_por',
                              'atualizado_em'])
    _avisar(t.clinica, [t.solicitante.usuario, t.colega.usuario], 'Troca de plantão aprovada', t.resumo(),
            _link('escala:minha'), usuario)
    return t


def expirar_trocas(clinica):
    """Pedidos em andamento cujo plantão já começou deixam de valer."""
    agora = timezone.now()
    for t in Troca.objects.filter(clinica=clinica, status__in=Troca.ABERTAS).select_related('turno', 'turno_colega'):
        inicios = [t.turno.periodo(t.data)[0]] + ([t.turno_colega.periodo(t.data_colega)[0]] if t.permuta else [])
        if min(inicios) <= agora:
            t.status = 'expirada'
            t.save(update_fields=['status', 'atualizado_em'])
