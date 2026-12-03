"""Escala de enfermagem: profissionais, turnos, setores com equipe mínima e escala mensal por setor."""
import calendar
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from contas.models import ClinicaModel

# Faixas do dia usadas na conferência da equipe mínima: um turno cobre a faixa se está em serviço no ponto dela.
# A noite de um dia é a madrugada seguinte (01:00 do dia seguinte).
FAIXAS = [('M', 'Manhã', time(10, 0), 0), ('T', 'Tarde', time(16, 0), 0), ('N', 'Noite', time(1, 0), 1)]
NOTURNO_INICIO, NOTURNO_FIM = time(22, 0), time(5, 0)  # adicional noturno (CLT art. 73)


def _aware(d, t):
    return timezone.make_aware(datetime.combine(d, t))


class Setor(ClinicaModel):
    nome = models.CharField(max_length=80)
    unidade = models.ForeignKey('internacao.Unidade', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='setores_escala', verbose_name='Unidade de internação',
                                help_text='Vinculada a uma unidade, a equipe de plantão aparece no mapa de leitos.')
    min_enf_dia = models.PositiveSmallIntegerField('Enfermeiros (manhã e tarde)', default=0)
    min_tec_dia = models.PositiveSmallIntegerField('Técnicos / auxiliares (manhã e tarde)', default=0)
    min_enf_noite = models.PositiveSmallIntegerField('Enfermeiros (noite)', default=0)
    min_tec_noite = models.PositiveSmallIntegerField('Técnicos / auxiliares (noite)', default=0)
    ordem = models.PositiveSmallIntegerField('Ordem', default=0)
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ['ordem', 'nome']
        verbose_name = 'Setor da escala'

    def __str__(self):
        return self.nome

    def minimo(self, faixa):
        """(enfermeiros, técnicos/auxiliares) exigidos na faixa."""
        if faixa == 'N':
            return self.min_enf_noite, self.min_tec_noite
        return self.min_enf_dia, self.min_tec_dia


class Turno(ClinicaModel):
    sigla = models.CharField(max_length=4, help_text='Aparece na grade da escala (ex.: M, T, D, N).')
    nome = models.CharField(max_length=60)
    inicio = models.TimeField('Início')
    fim = models.TimeField('Término', help_text='Menor que o início: termina no dia seguinte. Igual ao início: '
                                                '24 horas.')
    intervalo_min = models.PositiveSmallIntegerField('Intervalo (min)', default=0,
                                                     help_text='Descontado das horas trabalhadas.')
    cor = models.CharField(max_length=7, default='#0F7A68')
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ['inicio', 'sigla']
        constraints = [models.UniqueConstraint(fields=['clinica', 'sigla'], name='turno_sigla_unica')]

    def __str__(self):
        return f'{self.sigla} - {self.nome} ({self.inicio:%H:%M}-{self.fim:%H:%M})'

    @property
    def duracao_min(self):
        ini = self.inicio.hour * 60 + self.inicio.minute
        fim = self.fim.hour * 60 + self.fim.minute
        d = (fim - ini) % (24 * 60)
        return d or 24 * 60

    @property
    def horas(self):
        return round(max(self.duracao_min - self.intervalo_min, 0) / 60, 2)

    def periodo(self, d):
        ini = _aware(d, self.inicio)
        return ini, ini + timedelta(minutes=self.duracao_min)

    def faixas(self):
        """Faixas (M, T, N) do próprio dia cobertas por este turno."""
        base = date(2000, 1, 3)
        ini, fim = self.periodo(base)
        return [f for f, _, ponto, desloc in FAIXAS if ini <= _aware(base + timedelta(days=desloc), ponto) < fim]

    def minutos_noturnos(self):
        base = date(2000, 1, 3)
        ini, fim = self.periodo(base)
        total = 0
        for k in (-1, 0, 1):
            j_ini = _aware(base + timedelta(days=k), NOTURNO_INICIO)
            j_fim = _aware(base + timedelta(days=k + 1), NOTURNO_FIM)
            total += max((min(fim, j_fim) - max(ini, j_ini)).total_seconds(), 0) / 60
        return int(total)


class Profissional(ClinicaModel):
    CATEGORIAS = [('enfermeiro', 'Enfermeiro(a)'), ('tecnico', 'Técnico(a) de enfermagem'),
                  ('auxiliar', 'Auxiliar de enfermagem'), ('outro', 'Outro')]
    VINCULOS = [('clt', 'CLT'), ('estatutario', 'Estatutário'), ('pj', 'PJ / cooperado'), ('outro', 'Outro')]
    SIGLA_CATEGORIA = {'enfermeiro': 'Enf', 'tecnico': 'Téc', 'auxiliar': 'Aux', 'outro': ''}

    nome = models.CharField(max_length=120)
    categoria = models.CharField(max_length=12, choices=CATEGORIAS, default='tecnico')
    coren = models.CharField('COREN', max_length=20, blank=True)
    coren_uf = models.CharField('UF do COREN', max_length=2, blank=True)
    setor = models.ForeignKey(Setor, on_delete=models.SET_NULL, null=True, blank=True, related_name='lotados',
                              verbose_name='Setor de lotação',
                              help_text='O profissional já aparece na escala deste setor.')
    vinculo = models.CharField('Vínculo', max_length=12, choices=VINCULOS, default='clt')
    carga_mensal = models.PositiveSmallIntegerField('Carga horária mensal (h)', default=180)
    telefone = models.CharField('Celular', max_length=20, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='profissionais_escala', verbose_name='Usuário do sistema',
                                help_text='Para o profissional ver a própria escala em Minha escala.')
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ['nome']
        verbose_name = 'Profissional de enfermagem'
        verbose_name_plural = 'Profissionais de enfermagem'
        constraints = [models.UniqueConstraint(fields=['clinica', 'usuario'], condition=models.Q(usuario__isnull=False),
                                               name='profissional_usuario_unico')]

    def __str__(self):
        return self.nome

    @property
    def nivel(self):
        """'enf' (nível superior), 'tec' (nível médio) ou None."""
        return {'enfermeiro': 'enf', 'tecnico': 'tec', 'auxiliar': 'tec'}.get(self.categoria)

    @property
    def coren_completo(self):
        return f'COREN-{self.coren_uf} {self.coren}' if self.coren and self.coren_uf else self.coren

    @property
    def sigla_categoria(self):
        return self.SIGLA_CATEGORIA.get(self.categoria, '')


class Escala(ClinicaModel):
    STATUS = [('rascunho', 'Rascunho'), ('publicada', 'Publicada')]
    setor = models.ForeignKey(Setor, on_delete=models.PROTECT, related_name='escalas')
    competencia = models.DateField('Mês', help_text='Primeiro dia do mês.')
    status = models.CharField(max_length=10, choices=STATUS, default='rascunho')
    publicada_em = models.DateTimeField(null=True, blank=True)
    publicada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name='+')
    observacoes = models.TextField('Observações', blank=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+')

    class Meta:
        ordering = ['-competencia', 'setor__ordem', 'setor__nome']
        constraints = [models.UniqueConstraint(fields=['setor', 'competencia'], name='escala_setor_mes_unica')]

    def __str__(self):
        return f'{self.setor} - {self.competencia:%m/%Y}'

    @property
    def dias(self):
        n = calendar.monthrange(self.competencia.year, self.competencia.month)[1]
        return [self.competencia.replace(day=d) for d in range(1, n + 1)]

    @property
    def publicada(self):
        return self.status == 'publicada'


class Alocacao(models.Model):
    AUSENCIAS = [('FO', 'Folga'), ('FE', 'Férias'), ('LI', 'Licença / atestado'), ('CU', 'Curso / treinamento')]
    escala = models.ForeignKey(Escala, on_delete=models.CASCADE, related_name='alocacoes')
    profissional = models.ForeignKey(Profissional, on_delete=models.PROTECT, related_name='alocacoes')
    data = models.DateField()
    turno = models.ForeignKey(Turno, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    ausencia = models.CharField(max_length=2, choices=AUSENCIAS, blank=True)
    falta = models.BooleanField(default=False)
    cobertura = models.BooleanField(default=False, help_text='Lançada no plantão do dia para cobrir uma falta.')
    observacao = models.CharField('Observação', max_length=200, blank=True)

    class Meta:
        ordering = ['data']
        constraints = [models.UniqueConstraint(fields=['escala', 'profissional', 'data'], name='alocacao_unica')]

    def __str__(self):
        return f'{self.profissional} {self.data:%d/%m} {self.codigo}'

    @property
    def codigo(self):
        return self.turno.sigla if self.turno_id else self.ausencia

    def periodo(self):
        return self.turno.periodo(self.data) if self.turno_id else (None, None)


class Alteracao(models.Model):
    """Mudança feita depois da publicação (fica no histórico da escala)."""
    escala = models.ForeignKey(Escala, on_delete=models.CASCADE, related_name='alteracoes')
    profissional = models.ForeignKey(Profissional, on_delete=models.CASCADE, related_name='+')
    data = models.DateField()
    antes = models.CharField(max_length=20, blank=True)
    depois = models.CharField(max_length=20, blank=True)
    motivo = models.CharField(max_length=200, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-em']


class Troca(ClinicaModel):
    """Pedido de troca de plantão feito pelo profissional: o colega aceita e a coordenação aprova.
    Com contrapartida, os dois trocam plantões; sem ela, o colega só assume o plantão do solicitante."""
    STATUS = [('colega', 'Aguardando o colega'), ('coordenacao', 'Aguardando a coordenação'),
              ('aprovada', 'Aprovada'), ('recusada', 'Recusada'), ('cancelada', 'Cancelada'),
              ('expirada', 'Expirada')]
    ABERTAS = ('colega', 'coordenacao')

    solicitante = models.ForeignKey(Profissional, on_delete=models.CASCADE, related_name='trocas_pedidas')
    colega = models.ForeignKey(Profissional, on_delete=models.CASCADE, related_name='trocas_recebidas')
    # plantão que o solicitante entrega
    alocacao = models.ForeignKey(Alocacao, on_delete=models.SET_NULL, null=True, related_name='+')
    escala = models.ForeignKey(Escala, on_delete=models.CASCADE, related_name='+')
    data = models.DateField()
    turno = models.ForeignKey(Turno, on_delete=models.PROTECT, related_name='+')
    # plantão do colega que o solicitante assume (opcional)
    alocacao_colega = models.ForeignKey(Alocacao, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    escala_colega = models.ForeignKey(Escala, on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    data_colega = models.DateField(null=True, blank=True)
    turno_colega = models.ForeignKey(Turno, on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    motivo = models.CharField('Motivo', max_length=300, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default='colega')
    respondida_em = models.DateTimeField(null=True, blank=True)
    decidida_em = models.DateTimeField(null=True, blank=True)
    decidida_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='+')
    resposta = models.CharField('Resposta / motivo da recusa', max_length=300, blank=True)

    class Meta:
        ordering = ['-criado_em']

    def __str__(self):
        return f'Troca #{self.pk}: {self.solicitante} -> {self.colega}'

    @property
    def permuta(self):
        return self.turno_colega_id is not None

    @property
    def aberta(self):
        return self.status in self.ABERTAS

    def resumo(self):
        txt = f'{self.solicitante} entrega {self.turno.sigla} de {self.data:%d/%m} ({self.escala.setor}) a {self.colega}'
        if self.permuta:
            txt += f' e assume {self.turno_colega.sigla} de {self.data_colega:%d/%m} ({self.escala_colega.setor})'
        return txt
