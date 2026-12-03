from django import forms

from contas.crud import ClinicaModelForm
from contas.models import Usuario

from .models import Alocacao, Profissional, Setor, Turno


class ProfissionalForm(ClinicaModelForm):
    class Meta:
        model = Profissional
        fields = ['nome', 'categoria', 'coren', 'coren_uf', 'setor', 'vinculo', 'carga_mensal', 'telefone',
                  'usuario', 'ativo']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['usuario'].queryset = Usuario.objects.filter(vinculos__clinica=self.clinica).distinct()
        self.fields['usuario'].empty_label = 'Sem usuário'
        self.fields['setor'].empty_label = 'Sem lotação fixa'

    def clean_coren_uf(self):
        return self.cleaned_data['coren_uf'].upper()

    def clean_usuario(self):
        u = self.cleaned_data.get('usuario')
        if u and Profissional.objects.filter(clinica=self.clinica, usuario=u).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Este usuário já está ligado a outro profissional.')
        return u


class TurnoForm(ClinicaModelForm):
    class Meta:
        model = Turno
        fields = ['sigla', 'nome', 'inicio', 'fim', 'intervalo_min', 'cor', 'ativo']
        widgets = {'cor': forms.TextInput(attrs={'type': 'color'})}

    def clean_sigla(self):
        s = self.cleaned_data['sigla'].strip().upper()
        if s in dict(Alocacao.AUSENCIAS):
            raise forms.ValidationError(f'"{s}" é reservado para {dict(Alocacao.AUSENCIAS)[s].lower()}.')
        if not s.isalnum():
            raise forms.ValidationError('Use só letras e números.')
        if Turno.objects.filter(clinica=self.clinica, sigla=s).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Já existe um turno com esta sigla.')
        return s


class SetorForm(ClinicaModelForm):
    class Meta:
        model = Setor
        fields = ['nome', 'unidade', 'min_enf_dia', 'min_tec_dia', 'min_enf_noite', 'min_tec_noite', 'ordem', 'ativo']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['unidade'].empty_label = 'Nenhuma (setor sem leitos)'
