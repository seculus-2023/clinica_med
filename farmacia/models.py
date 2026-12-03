from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from cadastros.models import Medico, Paciente
from contas.models import ClinicaModel


class Dispensacao(ClinicaModel):
    """Saída de medicamentos para um paciente (entrega para uso domiciliar ou administração na clínica)."""
    FINALIDADES = [('entrega', 'Entrega ao paciente (uso domiciliar)'),
                   ('administracao', 'Administração na clínica')]
    STATUS = [('concluida', 'Concluída'), ('estornada', 'Estornada')]

    numero = models.PositiveIntegerField('Nº', editable=False)
    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name='dispensacoes')
    finalidade = models.CharField(max_length=15, choices=FINALIDADES, default='entrega')
    data = models.DateTimeField('Data/hora', default=timezone.now)
    prescricao = models.ForeignKey('documentos.Documento', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='dispensacoes', verbose_name='Receita do sistema')
    prescricao_internacao = models.ForeignKey('internacao.Prescricao', on_delete=models.SET_NULL, null=True,
                                              blank=True, related_name='dispensacoes',
                                              verbose_name='Prescrição de internação')
    medico = models.ForeignKey(Medico, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                               verbose_name='Prescritor (da clínica)')
    prescritor_externo = models.CharField('Prescritor (receita externa)', max_length=150, blank=True)
    prescritor_registro = models.CharField('Registro do prescritor (CRM/UF)', max_length=40, blank=True)
    receita_numero = models.CharField('Nº da receita / notificação', max_length=40, blank=True)
    receita_data = models.DateField('Data da receita', null=True, blank=True)
    retirado_por = models.CharField('Retirado por', max_length=150, blank=True,
                                    help_text='Deixe vazio quando o próprio paciente retirar.')
    retirado_documento = models.CharField('Documento de quem retirou (RG/CPF)', max_length=30, blank=True)
    observacoes = models.TextField('Observações', blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default='concluida', editable=False)
    valor_total = models.DecimalField('Valor cobrado (R$)', max_digits=12, decimal_places=2, default=0,
                                      editable=False)
    lancamento = models.ForeignKey('financeiro.Lancamento', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', editable=False)
    estornado_em = models.DateTimeField(null=True, blank=True, editable=False)
    estorno_motivo = models.CharField('Motivo do estorno', max_length=250, blank=True, editable=False)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+', editable=False)

    class Meta:
        ordering = ['-data', '-id']
        verbose_name = 'Dispensação'
        verbose_name_plural = 'Dispensações'
        constraints = [models.UniqueConstraint(fields=['clinica', 'numero'], name='farmacia_dispensacao_numero')]

    def __str__(self):
        return f'Dispensação nº {self.numero} - {self.paciente}'

    @property
    def estornada(self):
        return self.status == 'estornada'

    @property
    def tem_controlado(self):
        return any(i.controlado for i in self.itens.all())

    @property
    def prescritor_txt(self):
        if self.medico_id:
            reg = self.medico.registro_completo
            return f'{self.medico}{" - " + reg if reg else ""}'
        if self.prescritor_externo:
            return ' - '.join(x for x in [self.prescritor_externo, self.prescritor_registro] if x)
        return ''

    @property
    def quem_retirou(self):
        return self.retirado_por or self.paciente.nome

    @property
    def documento_retirada(self):
        return self.retirado_documento or (self.paciente.cpf or self.paciente.rg)


class ItemDispensacao(models.Model):
    dispensacao = models.ForeignKey(Dispensacao, on_delete=models.CASCADE, related_name='itens')
    produto = models.ForeignKey('estoque.Produto', on_delete=models.PROTECT, related_name='dispensacoes')
    lote = models.CharField(max_length=50, blank=True)
    validade = models.DateField(null=True, blank=True)
    quantidade = models.DecimalField(max_digits=12, decimal_places=2)
    posologia = models.CharField(max_length=300, blank=True)
    valor_unitario = models.DecimalField('Valor unitário (R$)', max_digits=12, decimal_places=2, default=0)
    controlado = models.BooleanField(default=False)
    devolvido = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    item_prescricao = models.ForeignKey('documentos.ItemPrescricao', on_delete=models.SET_NULL, null=True,
                                        blank=True, related_name='dispensacoes')
    item_internacao = models.ForeignKey('internacao.ItemPrescrito', on_delete=models.SET_NULL, null=True,
                                        blank=True, related_name='dispensacoes')
    movimento = models.OneToOneField('estoque.MovimentoEstoque', on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='item_dispensacao')

    class Meta:
        ordering = ['id']
        verbose_name = 'Item dispensado'

    def __str__(self):
        return f'{self.quantidade} {self.produto}'

    @property
    def total(self):
        return (self.quantidade or 0) * (self.valor_unitario or 0)

    @property
    def pode_devolver(self):
        return (self.quantidade or 0) - (self.devolvido or 0)


class Devolucao(ClinicaModel):
    """Medicamento devolvido pelo paciente: volta ao estoque (mesmo lote) ou é registrado para descarte."""
    DESTINOS = [('estoque', 'Retorna ao estoque'), ('descarte', 'Descarte')]
    item = models.ForeignKey(ItemDispensacao, on_delete=models.CASCADE, related_name='devolucoes')
    quantidade = models.DecimalField(max_digits=12, decimal_places=2)
    destino = models.CharField(max_length=10, choices=DESTINOS, default='estoque')
    motivo = models.CharField(max_length=250, blank=True)
    data = models.DateField(default=timezone.localdate)
    movimento = models.OneToOneField('estoque.MovimentoEstoque', on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='devolucao_farmacia')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')

    class Meta:
        ordering = ['-data', '-id']
        verbose_name = 'Devolução'
        verbose_name_plural = 'Devoluções'

    def __str__(self):
        return f'Devolução {self.quantidade} {self.item.produto}'
