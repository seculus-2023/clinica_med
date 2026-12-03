from django import forms

from cadastros.models import Cid, Paciente
from contas.crud import Autocomplete, ClinicaModelForm, FormSimples

from .models import Internacao, Leito, Unidade


def leitos_disponiveis(clinica):
    return (Leito.objects.filter(clinica=clinica, ativo=True, unidade__ativo=True, status__in=('livre', 'reservado'))
            .select_related('unidade', 'reservado_para'))


class LeitoChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, lt):
        extra = [lt.get_acomodacao_display()]
        if lt.sexo:
            extra.append(lt.get_sexo_display())
        if lt.status == 'reservado':
            extra.append(f'reservado p/ {lt.reservado_para or "-"}')
        return f'{lt.unidade} · {lt.codigo} ({", ".join(extra)})'


class InternacaoForm(ClinicaModelForm):
    class Meta:
        model = Internacao
        fields = ['paciente', 'medico', 'data_admissao', 'carater', 'tipo', 'origem', 'cid', 'motivo', 'operadora',
                  'plano', 'carteirinha', 'guia_operadora', 'senha_autorizacao', 'dias_autorizados', 'previsao_alta', 'acompanhante',
                  'acompanhante_documento', 'observacoes']
        widgets = {'paciente': Autocomplete('cadastros:api_pacientes', Paciente),
                   'cid': Autocomplete('cadastros:api_cid', Cid),
                   'motivo': forms.Textarea(attrs={'rows': 2}), 'observacoes': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            del self.fields['paciente']
        else:
            self.fields['leito'] = LeitoChoiceField(queryset=leitos_disponiveis(self.clinica), label='Leito',
                                                    empty_label='Escolha um leito livre')
            self.fields['leito'].widget.attrs['class'] = 'form-select'
            self.order_fields(['paciente', 'leito'])

    def clean(self):
        d = super().clean()
        if d.get('plano') and d.get('operadora') and d['plano'].operadora_id != d['operadora'].pk:
            self.add_error('plano', 'O plano não é do convênio escolhido.')
        if d.get('previsao_alta') and d.get('data_admissao') and d['previsao_alta'] < d['data_admissao'].date():
            self.add_error('previsao_alta', 'A previsão de alta é anterior à admissão.')
        return d


class TransferenciaForm(FormSimples):
    leito = LeitoChoiceField(queryset=Leito.objects.none(), label='Leito de destino',
                             empty_label='Escolha o leito de destino')
    data = forms.DateTimeField(label='Data/hora', required=False, help_text='Vazio = agora')
    motivo = forms.CharField(max_length=250, required=False)
    higienizar = forms.BooleanField(label='Leito de origem vai para higienização', required=False, initial=True)

    def __init__(self, *args, clinica=None, atual=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = leitos_disponiveis(clinica)
        if atual is not None:
            qs = qs.exclude(pk=atual.pk)
        self.fields['leito'].queryset = qs


class AltaForm(FormSimples):
    tipo_saida = forms.ChoiceField(label='Tipo de saída', choices=[('', 'Escolha')] + Internacao.SAIDAS)
    data = forms.DateTimeField(label='Data/hora da saída', required=False, help_text='Vazio = agora')
    cid_saida = forms.ModelChoiceField(queryset=Cid.objects.all(), required=False, label='CID de saída',
                                       widget=Autocomplete('cadastros:api_cid', Cid))
    destino = forms.CharField(label='Hospital de destino (transferência)', max_length=150, required=False)
    resumo = forms.CharField(label='Resumo da alta', widget=forms.Textarea(attrs={'rows': 4}), required=False,
                             help_text='Evolução, procedimentos realizados, condições de saída e orientações.')
    higienizar = forms.BooleanField(label='Leito vai para higienização', required=False, initial=True)


class BloqueioForm(FormSimples):
    status = forms.ChoiceField(label='Situação', choices=[(s, n) for s, n in Leito.STATUS if s in Leito.INDISPONIVEIS])
    motivo = forms.CharField(max_length=200)


class UnidadeForm(ClinicaModelForm):
    criar_leitos = forms.IntegerField(label='Criar leitos', required=False, min_value=1, max_value=200,
                                      help_text='Opcional: quantos leitos criar agora nesta unidade.')
    prefixo = forms.CharField(label='Prefixo dos leitos', max_length=12, required=False,
                              help_text='Ex.: "2" gera 2-01, 2-02... Vazio = 01, 02...')
    acomodacao = forms.ChoiceField(label='Acomodação dos leitos criados', choices=Leito.ACOMODACOES,
                                   required=False)

    class Meta:
        model = Unidade
        exclude = []

    def _save_m2m(self):
        super()._save_m2m()
        qtd = self.cleaned_data.get('criar_leitos')
        if qtd:
            criar_leitos(self.instance, qtd, self.cleaned_data.get('prefixo', '').strip(),
                         self.cleaned_data.get('acomodacao') or 'enfermaria')


def criar_leitos(unidade, qtd, prefixo='', acomodacao='enfermaria'):
    existentes = set(unidade.leitos.values_list('codigo', flat=True))
    n, criados = 0, 0
    while criados < qtd:
        n += 1
        codigo = f'{prefixo}-{n:02d}' if prefixo else f'{n:02d}'
        if codigo in existentes:
            continue
        Leito.objects.create(clinica=unidade.clinica, unidade=unidade, codigo=codigo, acomodacao=acomodacao)
        criados += 1
    return criados


class LeitoForm(ClinicaModelForm):
    class Meta:
        model = Leito
        exclude = []

    def clean(self):
        d = super().clean()
        if self.instance.pk and self.instance.status == 'ocupado':
            if d.get('ativo') is False:
                self.add_error('ativo', 'Leito ocupado não pode ser inativado: dê alta ou transfira o paciente.')
            if d.get('unidade') and d['unidade'].pk != self.instance.unidade_id:
                self.add_error('unidade', 'Leito ocupado não pode mudar de unidade.')
        return d


class PrecoHospitalarForm(ClinicaModelForm):
    class Meta:
        from .models import PrecoHospitalar
        model = PrecoHospitalar
        exclude = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from estoque.models import Produto
        self.fields['produto'].queryset = Produto.objects.filter(clinica=self.clinica, ativo=True).filter(
            categoria__in=('medicamento', 'material', 'insumo'))

    def clean(self):
        d = super().clean()
        g = d.get('grupo')
        if g == 'diaria' and not d.get('acomodacao'):
            self.add_error('acomodacao', 'Informe a acomodação da diária.')
        if g != 'diaria' and d.get('acomodacao'):
            self.add_error('acomodacao', 'Acomodação só se aplica a diárias.')
        if d.get('produto') and g not in ('medicamento', 'material', 'opme', 'gas'):
            self.add_error('produto', 'Produto só se aplica a medicamentos, materiais, OPME e gases.')
        return d
