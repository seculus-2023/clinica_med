"""Aluguel de salas e equipamentos para profissionais (locatários)."""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from contas.models import ClinicaModel

CATEGORIAS_ITEM = [('equipamento', 'Equipamento'), ('instrumental', 'Instrumental'),
                   ('material', 'Material / insumo'), ('mobiliario', 'Mobiliário'),
                   ('preparo', 'Preparo / limpeza')]

STATUS_ATIVOS = ('solicitada', 'confirmada', 'em_uso')


class ItemComposicao(ClinicaModel):
    """O que a sala (ou o equipamento) tem e precisa estar pronto antes de cada locação."""
    recurso = models.ForeignKey('agenda.Recurso', on_delete=models.CASCADE, related_name='composicao_itens')
    categoria = models.CharField(max_length=15, choices=CATEGORIAS_ITEM, default='equipamento')
    descricao = models.CharField('Item', max_length=150)
    quantidade = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    produto = models.ForeignKey('estoque.Produto', on_delete=models.SET_NULL, null=True, blank=True,
                                verbose_name='Produto do estoque',
                                help_text='Materiais: o checklist avisa se o saldo do estoque não cobre a quantidade.')
    quantidade_inclusa = models.DecimalField(
        'Qtd. inclusa no aluguel', max_digits=10, decimal_places=2, default=0,
        help_text='Materiais: consumo até esta quantidade não é cobrado; o que passar é.')
    conferir_devolucao = models.BooleanField('Conferir na devolução', default=True)
    ordem = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['ordem', 'categoria', 'descricao']
        verbose_name = 'Item da composição'
        verbose_name_plural = 'Composição da sala'

    def __str__(self):
        return f'{self.descricao} ({self.quantidade:g})'


class Locacao(ClinicaModel):
    STATUS = [('solicitada', 'Solicitada'), ('confirmada', 'Confirmada'), ('em_uso', 'Em uso'),
              ('concluida', 'Concluída'), ('cancelada', 'Cancelada'), ('recusada', 'Recusada')]
    CORES = {'solicitada': 'warning', 'confirmada': 'primary', 'em_uso': 'info', 'concluida': 'success',
             'cancelada': 'secondary', 'recusada': 'danger'}
    MODALIDADES = [('hora', 'Por hora'), ('periodo', 'Por período'), ('dia', 'Diária')]
    ORIGENS = [('recepcao', 'Recepção'), ('app_medico', 'App do médico')]

    recurso = models.ForeignKey('agenda.Recurso', on_delete=models.PROTECT, related_name='locacoes',
                                verbose_name='Sala / equipamento')
    medico = models.ForeignKey('cadastros.Medico', on_delete=models.PROTECT, related_name='locacoes',
                               verbose_name='Profissional (locatário)')
    inicio = models.DateTimeField('Início')
    fim = models.DateTimeField('Término')
    modalidade = models.CharField(max_length=10, choices=MODALIDADES, default='hora')
    finalidade = models.CharField('Finalidade / procedimento', max_length=150, blank=True,
                                  help_text='Ex.: atendimentos de consultório, pequena cirurgia.')
    valor_sala = models.DecimalField('Valor da sala (R$)', max_digits=10, decimal_places=2, default=0,
                                     editable=False)
    valor_equipamentos = models.DecimalField('Valor dos equipamentos (R$)', max_digits=10, decimal_places=2,
                                             default=0, editable=False)
    desconto = models.DecimalField('Desconto (R$)', max_digits=10, decimal_places=2, default=0)
    valor = models.DecimalField('Valor total (R$)', max_digits=10, decimal_places=2, default=0, editable=False)
    multa = models.DecimalField('Multa de cancelamento (R$)', max_digits=10, decimal_places=2, default=0,
                                editable=False)
    status = models.CharField(max_length=12, choices=STATUS, default='solicitada')
    origem = models.CharField(max_length=12, choices=ORIGENS, default='recepcao', editable=False)
    observacoes = models.TextField('Observações', blank=True)
    motivo = models.CharField('Motivo (recusa/cancelamento)', max_length=250, blank=True, editable=False)
    confirmado_em = models.DateTimeField(null=True, blank=True, editable=False)
    confirmado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='+', editable=False)
    preparo_ok_em = models.DateTimeField('Sala pronta em', null=True, blank=True, editable=False)
    entregue_em = models.DateTimeField('Entregue ao profissional em', null=True, blank=True, editable=False)
    devolvido_em = models.DateTimeField('Devolvida em', null=True, blank=True, editable=False)
    cancelado_em = models.DateTimeField(null=True, blank=True, editable=False)
    consumo_registrado_em = models.DateTimeField('Consumo de materiais informado em', null=True, blank=True,
                                                 editable=False)
    lancamento_materiais = models.ForeignKey('financeiro.Lancamento', on_delete=models.SET_NULL, null=True,
                                             blank=True, related_name='+', editable=False)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', editable=False)

    class Meta:
        ordering = ['inicio']
        verbose_name = 'Locação de sala / equipamento'
        verbose_name_plural = 'Locações de salas e equipamentos'

    def __str__(self):
        return f'{self.recurso} - {self.medico} ({timezone.localtime(self.inicio):%d/%m/%Y %H:%M})'

    @property
    def cor(self):
        return self.CORES.get(self.status, 'secondary')

    @property
    def ativa(self):
        return self.status in STATUS_ATIVOS

    @property
    def horas(self):
        return Decimal((self.fim - self.inicio).total_seconds()) / 3600

    @property
    def periodo_txt(self):
        ini, fim = timezone.localtime(self.inicio), timezone.localtime(self.fim)
        if ini.date() == fim.date():
            return f'{ini:%d/%m/%Y} {ini:%H:%M}–{fim:%H:%M}'
        return f'{ini:%d/%m/%Y %H:%M} a {fim:%d/%m/%Y %H:%M}'

    def pendentes(self, fase):
        return self.checklist.filter(fase=fase, situacao='pendente')

    @property
    def preparo_completo(self):
        itens = self.checklist.filter(fase='preparo')
        return itens.exists() and not itens.filter(situacao='pendente').exists()

    @property
    def devolucao_completa(self):
        return not self.checklist.filter(fase='devolucao', situacao='pendente').exists()

    @property
    def lancamento(self):
        """Conta a receber do aluguel (a de materiais fica em `lancamento_materiais`)."""
        qs = self.lancamentos.exclude(status='cancelado')
        if self.lancamento_materiais_id:
            qs = qs.exclude(pk=self.lancamento_materiais_id)
        return qs.order_by('-id').first()

    @property
    def valor_materiais(self):
        return sum((c.valor for c in self.consumos.all()), Decimal('0'))

    @property
    def exige_consumo(self):
        """A sala (ou equipamento) tem materiais de estoque: a devolução pede o consumo, mesmo que zero."""
        recursos = [self.recurso_id, *self.equipamentos.values_list('recurso_id', flat=True)]
        return ItemComposicao.objects.filter(recurso_id__in=recursos, produto__isnull=False).exists()


class LocacaoEquipamento(models.Model):
    """Equipamento alugado junto com a sala (adicional)."""
    locacao = models.ForeignKey(Locacao, on_delete=models.CASCADE, related_name='equipamentos')
    recurso = models.ForeignKey('agenda.Recurso', on_delete=models.PROTECT, related_name='locacoes_adicionais')
    valor = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    class Meta:
        unique_together = ('locacao', 'recurso')

    def __str__(self):
        return str(self.recurso)


class ChecklistItem(models.Model):
    FASES = [('preparo', 'Preparo da sala (antes)'), ('devolucao', 'Devolução (depois)')]
    SITUACOES = [('pendente', 'Pendente'), ('ok', 'OK'), ('problema', 'Com problema')]
    locacao = models.ForeignKey(Locacao, on_delete=models.CASCADE, related_name='checklist')
    fase = models.CharField(max_length=10, choices=FASES, default='preparo')
    categoria = models.CharField(max_length=15, choices=CATEGORIAS_ITEM, default='equipamento')
    descricao = models.CharField('Item', max_length=150)
    quantidade = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    produto = models.ForeignKey('estoque.Produto', on_delete=models.SET_NULL, null=True, blank=True)
    situacao = models.CharField(max_length=10, choices=SITUACOES, default='pendente')
    observacao = models.CharField('Observação', max_length=250, blank=True)
    conferido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name='+')
    conferido_em = models.DateTimeField(null=True, blank=True)
    ordem = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['fase', 'ordem', 'id']

    def __str__(self):
        return self.descricao

    @property
    def estoque_insuficiente(self):
        return bool(self.produto_id and self.produto.saldo < self.quantidade)


class ConsumoMaterial(ClinicaModel):
    """Material do estoque consumido pelo locatário: baixa no estoque e cobrança ao profissional."""
    locacao = models.ForeignKey(Locacao, on_delete=models.CASCADE, related_name='consumos')
    produto = models.ForeignKey('estoque.Produto', on_delete=models.PROTECT, related_name='consumos_locacao')
    quantidade = models.DecimalField(max_digits=10, decimal_places=2)
    inclusa = models.DecimalField('Qtd. inclusa (sem cobrança)', max_digits=10, decimal_places=2, default=0)
    valor_unitario = models.DecimalField('Valor unitário (R$)', max_digits=12, decimal_places=2, default=0)
    valor = models.DecimalField('Valor cobrado (R$)', max_digits=12, decimal_places=2, default=0)
    movimento = models.ForeignKey('estoque.MovimentoEstoque', on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='+')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')

    class Meta:
        ordering = ['id']
        verbose_name = 'Material consumido'
        verbose_name_plural = 'Materiais consumidos'

    def __str__(self):
        return f'{self.quantidade:g} {self.produto}'

    @property
    def cobrada(self):
        return self.quantidade - self.inclusa
