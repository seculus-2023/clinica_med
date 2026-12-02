from datetime import datetime

from django import forms
from django.forms import inlineformset_factory
from django.utils import timezone

from agenda.models import Recurso
from contas.crud import ClinicaModelForm, FormSimples, estilizar_campos

from .models import ItemComposicao, Locacao


def _equipamentos(clinica):
    return Recurso.objects.filter(clinica=clinica, tipo='equipamento', aluguel=True, ativo=True)


class LocacaoForm(ClinicaModelForm):
    equipamentos = forms.ModelMultipleChoiceField(
        label='Equipamentos adicionais', queryset=Recurso.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple, help_text='Cobrados junto com a sala, na mesma modalidade.')
    confirmar_agora = forms.BooleanField(label='Já confirmar (gera o financeiro e o checklist)', required=False,
                                         initial=True)

    class Meta:
        model = Locacao
        fields = ['recurso', 'medico', 'inicio', 'fim', 'modalidade', 'equipamentos', 'desconto', 'finalidade',
                  'observacoes']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['recurso'].queryset = self.fields['recurso'].queryset.filter(aluguel=True)
        self.fields['equipamentos'].queryset = _equipamentos(self.clinica)
        self.fields['desconto'].required = False
        if self.instance.pk:
            del self.fields['confirmar_agora']
            self.initial['equipamentos'] = list(self.instance.equipamentos.values_list('recurso_id', flat=True))
            if self.instance.status == 'confirmada':
                for c in ('recurso', 'medico'):
                    self.fields[c].disabled = True
                    self.fields[c].help_text = 'Para trocar, cancele e faça nova reserva.'


class ItemComposicaoForm(forms.ModelForm):
    class Meta:
        model = ItemComposicao
        fields = ['categoria', 'descricao', 'quantidade', 'produto', 'quantidade_inclusa', 'conferir_devolucao',
                  'ordem']

    def __init__(self, *args, clinica=None, **kwargs):
        super().__init__(*args, **kwargs)
        from estoque.models import Produto
        self.fields['produto'].queryset = Produto.objects.filter(clinica=clinica, ativo=True)
        self.fields['produto'].required = False
        estilizar_campos(self)


ComposicaoFormSet = inlineformset_factory(Recurso, ItemComposicao, form=ItemComposicaoForm, extra=3,
                                          can_delete=True)


class SolicitarForm(FormSimples):
    """Reserva feita pelo próprio profissional no app."""
    data = forms.DateField(label='Data')
    hora_inicio = forms.TimeField(label='Das')
    hora_fim = forms.TimeField(label='Até')
    modalidade = forms.ChoiceField(label='Cobrança', choices=Locacao.MODALIDADES)
    equipamentos = forms.ModelMultipleChoiceField(label='Equipamentos adicionais', queryset=Recurso.objects.none(),
                                                  required=False, widget=forms.CheckboxSelectMultiple)
    finalidade = forms.CharField(label='Finalidade / procedimento', max_length=150, required=False)
    observacoes = forms.CharField(label='Observações para a clínica', required=False,
                                  widget=forms.Textarea(attrs={'rows': 2}))

    def __init__(self, *args, recurso=None, medico=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.recurso, self.medico = recurso, medico
        self.fields['modalidade'].choices = [(c, r) for c, r, _ in recurso.modalidades()]
        equip = _equipamentos(recurso.clinica).exclude(pk=recurso.pk)
        self.fields['equipamentos'].queryset = equip.filter(pk__in=[e.pk for e in equip if e.autorizado(medico)])
        if not self.fields['equipamentos'].queryset.exists():
            del self.fields['equipamentos']

    def clean(self):
        d = super().clean()
        if d.get('data') and d.get('hora_inicio') and d.get('hora_fim'):
            tz = timezone.get_current_timezone()
            d['inicio'] = timezone.make_aware(datetime.combine(d['data'], d['hora_inicio']), tz)
            d['fim'] = timezone.make_aware(datetime.combine(d['data'], d['hora_fim']), tz)
            if d['fim'] <= d['inicio']:
                self.add_error('hora_fim', 'O término deve ser depois do início.')
        return d
