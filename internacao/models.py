"""Internação hospitalar: unidades, leitos, admissão, transferência e alta (com o histórico de ocupação)."""
from datetime import timedelta
from decimal import Decimal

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
    guia_operadora = models.CharField('Nº da guia de solicitação na operadora', max_length=20, blank=True)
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


# ====================================================================== prescrição e checagem
class Prescricao(ClinicaModel):
    """Prescrição médica da internação, com validade (normalmente 24h). Uma nova substitui a vigente."""
    STATUS = [('ativa', 'Ativa'), ('substituida', 'Substituída'), ('encerrada', 'Encerrada')]
    internacao = models.ForeignKey(Internacao, on_delete=models.CASCADE, related_name='prescricoes')
    medico = models.ForeignKey(Medico, on_delete=models.PROTECT, related_name='prescricoes_internacao',
                               verbose_name='Prescritor')
    inicio = models.DateTimeField('Início da validade', default=timezone.now)
    fim = models.DateTimeField('Fim da validade')
    status = models.CharField(max_length=12, choices=STATUS, default='ativa')
    encerrada_em = models.DateTimeField(null=True, blank=True)
    observacoes = models.TextField('Orientações gerais', blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')

    class Meta:
        ordering = ['-inicio', '-id']
        verbose_name = 'Prescrição de internação'
        verbose_name_plural = 'Prescrições de internação'

    def __str__(self):
        return f'Prescrição de {timezone.localtime(self.inicio):%d/%m/%Y %H:%M} - {self.internacao.paciente}'

    @property
    def vigente(self):
        return self.status == 'ativa' and self.inicio <= timezone.now() < self.fim

    @property
    def vencida(self):
        return self.status == 'ativa' and timezone.now() >= self.fim


class ItemPrescrito(models.Model):
    TIPOS = [('medicamento', 'Medicamento'), ('solucao', 'Solução / hidratação'), ('dieta', 'Dieta'),
             ('cuidado', 'Cuidado de enfermagem'), ('outro', 'Outro')]
    VIAS = [('', '-'), ('VO', 'Oral (VO)'), ('EV', 'Endovenosa (EV)'), ('IM', 'Intramuscular (IM)'),
            ('SC', 'Subcutânea (SC)'), ('SL', 'Sublingual (SL)'), ('INAL', 'Inalatória'), ('NEB', 'Nebulização'),
            ('TOP', 'Tópica'), ('RET', 'Retal'), ('SNE', 'Sonda (SNE/SNG/GTT)'), ('OFT', 'Oftálmica'),
            ('OTO', 'Otológica'), ('NAS', 'Nasal'), ('TD', 'Transdérmica'), ('OUT', 'Outra')]
    FREQUENCIAS = [('h1', '1/1h'), ('h2', '2/2h'), ('h3', '3/3h'), ('h4', '4/4h'), ('h6', '6/6h'), ('h8', '8/8h'),
                   ('h12', '12/12h'), ('h24', '1x ao dia (24/24h)'), ('horarios', 'Horários definidos'),
                   ('unica', 'Dose única / agora'), ('sn', 'Se necessário (SN)'), ('continuo', 'Contínuo / a critério')]

    prescricao = models.ForeignKey(Prescricao, on_delete=models.CASCADE, related_name='itens')
    ordem = models.PositiveIntegerField(default=0)
    tipo = models.CharField(max_length=12, choices=TIPOS, default='medicamento')
    medicamento = models.ForeignKey('cadastros.Medicamento', on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='+')
    descricao = models.CharField('Item (texto livre)', max_length=200, blank=True)
    dose = models.CharField(max_length=80, blank=True, help_text='Ex.: 1 g, 500 mg, 10 mL, 1 ampola')
    via = models.CharField(max_length=5, choices=VIAS, blank=True)
    frequencia = models.CharField('Frequência', max_length=10, choices=FREQUENCIAS, default='h8')
    primeiro_horario = models.TimeField('1º horário', null=True, blank=True)
    horarios = models.CharField('Horários', max_length=120, blank=True, help_text='Ex.: 08:00, 14:00, 20:00')
    observacao = models.CharField('Observação', max_length=250, blank=True,
                                  help_text='Diluição, velocidade de infusão, condição para o SN...')
    suspenso_em = models.DateTimeField(null=True, blank=True)
    suspenso_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='+')
    motivo_suspensao = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['ordem', 'id']
        verbose_name = 'Item da prescrição'

    def __str__(self):
        return self.nome

    @property
    def nome(self):
        return self.descricao or (str(self.medicamento) if self.medicamento else '')

    @property
    def suspenso(self):
        return self.suspenso_em is not None

    @property
    def intervalo_horas(self):
        return int(self.frequencia[1:]) if self.frequencia.startswith('h') else None

    @property
    def checavel(self):
        """Gera horários a checar (SN é checado quando administrado; contínuo não tem horário)."""
        return self.frequencia not in ('sn', 'continuo')

    @property
    def resumo(self):
        partes = [self.dose, self.get_via_display() if self.via else '', self.get_frequencia_display()]
        if self.frequencia == 'horarios' and self.horarios:
            partes[-1] = self.horarios
        return ' · '.join(p for p in partes if p)


class Dose(ClinicaModel):
    """Horário aprazado de um item (ou dose SN registrada) e a checagem da enfermagem."""
    STATUS = [('pendente', 'Pendente'), ('administrado', 'Administrado / realizado'),
              ('nao_administrado', 'Não administrado'), ('suspenso', 'Suspenso')]
    MOTIVOS = [('recusa', 'Recusa do paciente'), ('jejum', 'Paciente em jejum'),
               ('ausente', 'Paciente fora do leito (exame/cirurgia)'), ('falta', 'Medicamento em falta'),
               ('condicao', 'Condição clínica (ex.: PA baixa, vômito)'), ('ordem_medica', 'Ordem médica verbal'),
               ('outro', 'Outro')]
    ATRASO_MIN = 30  # tolerância antes de marcar como atrasada

    item = models.ForeignKey(ItemPrescrito, on_delete=models.CASCADE, related_name='doses')
    internacao = models.ForeignKey(Internacao, on_delete=models.CASCADE, related_name='doses')
    horario = models.DateTimeField('Horário aprazado')
    status = models.CharField(max_length=16, choices=STATUS, default='pendente')
    realizado_em = models.DateTimeField(null=True, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')
    motivo = models.CharField(max_length=15, choices=MOTIVOS, blank=True)
    observacao = models.CharField('Observação', max_length=250, blank=True)
    extra = models.BooleanField('Dose SN', default=False)

    class Meta:
        ordering = ['horario', 'id']
        indexes = [models.Index(fields=['clinica', 'status', 'horario'])]

    def __str__(self):
        return f'{self.item} às {timezone.localtime(self.horario):%d/%m %H:%M}'

    @property
    def atrasada(self):
        return self.status == 'pendente' and self.horario < timezone.now() - timedelta(minutes=self.ATRASO_MIN)


# ====================================================================== conta hospitalar
GRUPOS_CONTA = [('diaria', 'Diárias'), ('taxa', 'Taxas e aluguéis'), ('procedimento', 'Procedimentos e honorários'),
                ('medicamento', 'Medicamentos'), ('material', 'Materiais'), ('gas', 'Gases medicinais'),
                ('opme', 'OPME'), ('outro', 'Outros')]
# tabela TISS padrão de cada grupo (18 diárias/taxas, 19 materiais, 20 medicamentos, 22 procedimentos, 00 própria)
TABELA_GRUPO = {'diaria': '18', 'taxa': '18', 'procedimento': '22', 'medicamento': '20', 'material': '19',
                'gas': '18', 'opme': '19', 'outro': '00'}


class PrecoHospitalar(ClinicaModel):
    """Tabela de preços da conta hospitalar (por convênio ou padrão/particular)."""
    grupo = models.CharField(max_length=12, choices=GRUPOS_CONTA, default='diaria')
    descricao = models.CharField('Descrição', max_length=150)
    codigo = models.CharField('Código (TUSS)', max_length=12, blank=True)
    tabela = models.CharField('Tabela TISS', max_length=2, blank=True,
                              help_text='18 diárias/taxas, 19 materiais, 20 medicamentos, 22 procedimentos, '
                                        '00 tabela própria. Vazio = padrão do grupo.')
    acomodacao = models.CharField('Acomodação (diárias)', max_length=12, choices=Leito.ACOMODACOES, blank=True,
                                  help_text='Para diárias: a diária desta acomodação.')
    produto = models.ForeignKey('estoque.Produto', on_delete=models.CASCADE, null=True, blank=True,
                                related_name='precos_hospitalares',
                                help_text='Para medicamentos e materiais: preço deste produto na conta.')
    operadora = models.ForeignKey('convenios.Operadora', on_delete=models.CASCADE, null=True, blank=True,
                                  related_name='precos_hospitalares', verbose_name='Convênio',
                                  help_text='Vazio = preço padrão (particular e convênios sem preço próprio).')
    valor = models.DecimalField('Valor (R$)', max_digits=12, decimal_places=2)
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ['grupo', 'descricao']
        verbose_name = 'Preço hospitalar'
        verbose_name_plural = 'Tabela de preços hospitalar'

    def __str__(self):
        return f'{self.get_grupo_display()} · {self.descricao}'

    @property
    def tabela_tiss(self):
        return self.tabela or TABELA_GRUPO.get(self.grupo, '00')


class ContaHospitalar(ClinicaModel):
    STATUS = [('aberta', 'Aberta'), ('fechada', 'Fechada (conferida)'), ('faturada', 'Faturada')]
    internacao = models.OneToOneField(Internacao, on_delete=models.CASCADE, related_name='conta')
    operadora = models.ForeignKey('convenios.Operadora', on_delete=models.PROTECT, null=True, blank=True,
                                  related_name='+', verbose_name='Convênio')
    plano = models.ForeignKey('convenios.Plano', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    status = models.CharField(max_length=10, choices=STATUS, default='aberta')
    valor_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    atualizada_em = models.DateTimeField(null=True, blank=True)
    fechada_em = models.DateTimeField(null=True, blank=True)
    fechada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='+')
    faturada_em = models.DateTimeField(null=True, blank=True)
    lancamento = models.ForeignKey('financeiro.Lancamento', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+')
    observacoes = models.TextField('Observações', blank=True)

    class Meta:
        ordering = ['-criado_em']
        verbose_name = 'Conta hospitalar'
        verbose_name_plural = 'Contas hospitalares'

    def __str__(self):
        return f'Conta da internação nº {self.internacao.numero}'

    @property
    def particular(self):
        return self.operadora_id is None

    def recalcular(self):
        self.valor_total = self.itens.aggregate(s=models.Sum('valor_total'))['s'] or 0
        self.save(update_fields=['valor_total', 'atualizado_em'])

    def totais(self):
        """{grupo: total} na ordem dos grupos."""
        somas = dict(self.itens.values_list('grupo').annotate(s=models.Sum('valor_total')))
        return [(g, nome, somas[g]) for g, nome in GRUPOS_CONTA if somas.get(g)]


class ItemConta(models.Model):
    ORIGENS = [('diaria', 'Diária automática'), ('farmacia', 'Farmácia (dispensação)'), ('manual', 'Lançamento manual')]
    conta = models.ForeignKey(ContaHospitalar, on_delete=models.CASCADE, related_name='itens')
    grupo = models.CharField(max_length=12, choices=GRUPOS_CONTA)
    data = models.DateField(default=timezone.localdate)
    codigo = models.CharField('Código', max_length=12, blank=True)
    tabela = models.CharField('Tabela TISS', max_length=2, blank=True)
    descricao = models.CharField('Descrição', max_length=150)
    unidade = models.CharField(max_length=20, blank=True)
    quantidade = models.DecimalField(max_digits=12, decimal_places=2, default=1)
    valor_unitario = models.DecimalField('Valor unitário (R$)', max_digits=12, decimal_places=2, default=0)
    valor_total = models.DecimalField(max_digits=14, decimal_places=2, default=0, editable=False)
    origem = models.CharField(max_length=10, choices=ORIGENS, default='manual')
    acomodacao = models.CharField(max_length=12, blank=True)
    item_dispensacao = models.OneToOneField('farmacia.ItemDispensacao', on_delete=models.SET_NULL, null=True,
                                            blank=True, related_name='item_conta')
    medico = models.ForeignKey(Medico, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                               verbose_name='Profissional executante')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')

    class Meta:
        ordering = ['grupo', 'data', 'id']
        verbose_name = 'Item da conta'

    def __str__(self):
        return f'{self.descricao} ({self.quantidade})'

    def save(self, *args, **kwargs):
        self.valor_total = ((self.quantidade or 0) * (self.valor_unitario or 0)).quantize(Decimal('0.01'))
        if not self.tabela:
            self.tabela = TABELA_GRUPO.get(self.grupo, '00')
        super().save(*args, **kwargs)
