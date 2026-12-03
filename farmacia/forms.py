from django import forms

from cadastros.models import Paciente
from contas.crud import Autocomplete, ClinicaModelForm
from estoque.views import MovimentoForm

from .models import Dispensacao
from .services import produtos_farmacia


class DispensacaoForm(ClinicaModelForm):
    cobrar = forms.BooleanField(label='Cobrar do paciente (gera conta a receber)', required=False)

    class Meta:
        model = Dispensacao
        fields = ['paciente', 'finalidade', 'data', 'medico', 'prescritor_externo', 'prescritor_registro',
                  'receita_numero', 'receita_data', 'retirado_por', 'retirado_documento', 'observacoes']
        widgets = {'paciente': Autocomplete('cadastros:api_pacientes', Paciente),
                   'observacoes': forms.Textarea(attrs={'rows': 2})}


class EntradaForm(MovimentoForm):
    """Entrada de medicamento: lote e validade obrigatórios (rastreabilidade)."""

    class Meta(MovimentoForm.Meta):
        fields = ['produto', 'quantidade', 'custo_unitario', 'lote', 'validade', 'data', 'fornecedor_cad',
                  'nota_fiscal', 'motivo']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.tipo = 'entrada'
        self.fields['produto'].queryset = produtos_farmacia(self.clinica)
        self.fields['produto'].help_text = 'Produtos da categoria medicamento ou vinculados ao cadastro de medicamentos.'
        for c in ('lote', 'validade'):
            self.fields[c].required = True

    def clean(self):
        self.cleaned_data['tipo'] = 'entrada'
        return super().clean()

