"""Internação hospitalar: unidades, leitos, admissão, transferência e alta (com o histórico de ocupação)."""
from django.conf import settings
from django.db import models
from django.utils import timezone

from cadastros.models import Cid, Medico, Paciente
from contas.models import ClinicaModel


class Unidade(ClinicaModel):
    """Setor de internação (ala, andar, UTI...)."""
    TIPOS = [('enfermaria', 'Enfermaria / clínica'), ('apartamento', 'Apartamentos'), ('uti', 'UTI adulto'),
             ('uti_ped', 'UTI pediátrica'), ('uti_neo', 'UTI neonatal'), ('semi', 'Semi-intensiva'),
             ('observacao', 'Observação / pronto-socorro'), ('hospital_dia', 'Hospital-dia'),
             ('maternidade', 'Maternidade / alojamento conjunto'), ('outro', 'Outra')]
    nome = models.CharField(max_length=100)
    tipo = models.CharField(max_length=15, choices=TIPOS, default='enfermaria')
    localizacao = models.CharField('Localização', max_length=100, blank=True, help_text='Ex.: 2º andar, ala B')
    ordem = models.PositiveIntegerField('Ordem no mapa', default=0)
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ['ordem', 'nome']
        verbose_name = 'Unidade de internação'
        verbose_name_plural = 'Unidades de internação'

    def __str__(self):
        return self.nome


class Leito(ClinicaModel):
    """Leito. A situação é mantida pelas operações (internar, transferir, alta, liberar, bloquear)."""
    ACOMODACOES = [('enfermaria', 'Enfermaria'), ('apartamento', 'Apartamento'), ('uti', 'UTI'),
                   ('semi', 'Semi-intensivo'), ('isolamento', 'Isolamento'), ('berco', 'Berço / incubadora'),
                   ('observacao', 'Observação / maca')]
    STATUS = [('livre', 'Livre'), ('ocupado', 'Ocupado'), ('reservado', 'Reservado'),
              ('higienizacao', 'Em higienização'), ('manutencao', 'Em manutenção'), ('bloqueado', 'Bloqueado')]
    SEXO = [('', 'Qualquer'), ('F', 'Feminino'), ('M', 'Masculino')]
    INDISPONIVEIS = ('manutencao', 'bloqueado')  # fora da conta de leitos operacionais

    unidade = models.ForeignKey(Unidade, on_delete=models.PROTECT, related_name='leitos')
    codigo = models.CharField('Leito', max_length=20, help_text='Ex.: 201-A')
    acomodacao = models.CharField('Acomodação', max_length=12, choices=ACOMODACOES, default='enfermaria')
    sexo = models.CharField('Restrição de sexo', max_length=1, choices=SEXO, blank=True)
    status = models.CharField('Situação', max_length=12, choices=STATUS, default='livre', editable=False)
    status_motivo = models.CharField('Motivo da situação', max_length=200, blank=True, editable=False)
    status_desde = models.DateTimeField(default=timezone.now, editable=False)
    reservado_para = models.ForeignKey(Paciente, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='+', editable=False)
    observacoes = models.CharField('Observações', max_length=200, blank=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ['unidade__ordem', 'unidade__nome', 'codigo']
        constraints = [models.UniqueConstraint(fields=['unidade', 'codigo'], name='internacao_leito_codigo')]

    def __str__(self):
        return f'{self.unidade} · {self.codigo}'

    @property
    def disponivel(self):
        return self.ativo and self.status in ('livre', 'reservado')

    @property
    def internacao_atual(self):
        return self.internacoes.filter(status='ativa').select_related('paciente', 'medico').first()


class Internacao(ClinicaModel):
    CARATER = [('eletiva', 'Eletiva'), ('urgencia', 'Urgência / emergência')]
    TIPOS = [('clinica', 'Clínica'), ('cirurgica', 'Cirúrgica'), ('obstetrica', 'Obstétrica'),
             ('pediatrica', 'Pediátrica'), ('psiquiatrica', 'Psiquiátrica'), ('hospital_dia', 'Hospital-dia'),
             ('outro', 'Outra')]
    ORIGENS = [('ambulatorio', 'Ambulatório / consultório'), ('pronto_socorro', 'Pronto-socorro'),
               ('transferencia', 'Transferência de outro hospital'), ('eletiva', 'Eletiva (agendada)'),
               ('outro', 'Outra')]
    STATUS = [('ativa', 'Internado'), ('encerrada', 'Encerrada')]
    SAIDAS = [('melhorado', 'Alta melhorado'), ('curado', 'Alta curado'), ('pedido', 'Alta a pedido'),
              ('administrativa', 'Alta administrativa'), ('evasao', 'Evasão'),
              ('transferencia', 'Transferência para outro hospital'), ('obito', 'Óbito')]

    numero = models.PositiveIntegerField('Nº', editable=False)
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name='internacoes')
    medico = models.ForeignKey(Medico, on_delete=models.PROTECT, related_name='internacoes',
                               verbose_name='Médico responsável')
    leito = models.ForeignKey(Leito, on_delete=models.PROTECT, related_name='internacoes', editable=False)
    data_admissao = models.DateTimeField('Admissão', default=timezone.now)
    carater = models.CharField('Caráter', max_length=10, choices=CARATER, default='eletiva')
    tipo = models.CharField('Tipo de internação', max_length=15, choices=TIPOS, default='clinica')
    origem = models.CharField(max_length=15, choices=ORIGENS, default='ambulatorio')
    cid = models.ForeignKey(Cid, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                            verbose_name='CID principal')
    motivo = models.TextField('Motivo / diagnóstico de admissão')
    operadora = models.ForeignKey('convenios.Operadora', on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='+', verbose_name='Convênio', help_text='Vazio = particular / SUS')
    plano = models.ForeignKey('convenios.Plano', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    carteirinha = models.CharField('Nº carteirinha', max_length=50, blank=True)
    senha_autorizacao = models.CharField('Senha de autorização', max_length=40, blank=True)
    dias_autorizados = models.PositiveIntegerField('Diárias autorizadas', null=True, blank=True)
    acompanhante = models.CharField(max_length=150, blank=True)
    acompanhante_documento = models.CharField('Documento do acompanhante', max_length=30, blank=True)
    previsao_alta = models.DateField('Previsão de alta', null=True, blank=True)
    observacoes = models.TextField('Observações', blank=True)

    status = models.CharField(max_length=10, choices=STATUS, default='ativa', editable=False)
    data_saida = models.DateTimeField('Saída', null=True, blank=True, editable=False)
    tipo_saida = models.CharField('Tipo de saída', max_length=15, choices=SAIDAS, blank=True, editable=False)
    cid_saida = models.ForeignKey(Cid, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                  editable=False, verbose_name='CID de saída')
    resumo_saida = models.TextField('Resumo da alta', blank=True, editable=False)
    destino_transferencia = models.CharField('Hospital de destino', max_length=150, blank=True, editable=False)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', editable=False)

    class Meta:
        ordering = ['-data_admissao', '-id']
        verbose_name = 'Internação'
        verbose_name_plural = 'Internações'
        constraints = [
            models.UniqueConstraint(fields=['clinica', 'numero'], name='internacao_numero'),
            # um paciente só pode estar internado uma vez, e um leito só pode ter um internado
            models.UniqueConstraint(fields=['paciente'], condition=models.Q(status='ativa'),
                                    name='internacao_paciente_ativa'),
            models.UniqueConstraint(fields=['leito'], condition=models.Q(status='ativa'),
                                    name='internacao_leito_ativo'),
        ]

    def __str__(self):
        return f'Internação nº {self.numero} - {self.paciente}'

    @property
    def ativa(self):
        return self.status == 'ativa'

    @property
    def obito(self):
        return self.tipo_saida == 'obito'

    @property
    def dias(self):
        """Dias de permanência (diárias): conta o dia de entrada; mínimo 1."""
        fim = timezone.localdate(self.data_saida) if self.data_saida else timezone.localdate()
        return max((fim - timezone.localdate(self.data_admissao)).days, 1)

    @property
    def alerta_autorizacao(self):
        return bool(self.ativa and self.dias_autorizados and self.dias >= self.dias_autorizados)

    @property
    def alerta_previsao(self):
        return bool(self.ativa and self.previsao_alta and self.previsao_alta < timezone.localdate())


class Movimentacao(models.Model):
    """Histórico de ocupação: cada período em que o paciente ficou em um leito."""
    TIPOS = [('admissao', 'Admissão'), ('transferencia', 'Transferência interna'), ('alta', 'Saída')]
    internacao = models.ForeignKey(Internacao, on_delete=models.CASCADE, related_name='movimentacoes')
    tipo = models.CharField(max_length=15, choices=TIPOS)
    data = models.DateTimeField(default=timezone.now)
    leito_origem = models.ForeignKey(Leito, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    leito_destino = models.ForeignKey(Leito, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    motivo = models.CharField(max_length=250, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')

    class Meta:
        ordering = ['data', 'id']
        verbose_name = 'Movimentação de leito'

    def __str__(self):
        return f'{self.get_tipo_display()} - {self.internacao}'
