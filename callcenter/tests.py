from datetime import date

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cadastros.models import Paciente
from contas.models import Clinica, Perfil, Usuario, Vinculo


class AniversariantesTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Clínica Teste')
        perfil = Perfil.objects.create(clinica=cls.clinica, nome='Call center', permissoes={'callcenter': 'editar'})
        cls.u = Usuario.objects.create_user('cc', password='x')
        Vinculo.objects.create(usuario=cls.u, clinica=cls.clinica, perfil=perfil)
        hoje = timezone.localdate()
        outro_mes = hoje.month % 12 + 1
        Paciente.objects.create(clinica=cls.clinica, nome='Ana Aniversariante', sexo='F', celular='11999990000',
                                data_nascimento=date(1990, hoje.month, 1))
        Paciente.objects.create(clinica=cls.clinica, nome='Bia Outro Mes', sexo='F',
                                data_nascimento=date(1985, outro_mes, 1))
        Paciente.objects.create(clinica=cls.clinica, nome='Caio Inativo', sexo='M', ativo=False,
                                data_nascimento=date(1980, hoje.month, 2))

    def test_fila_mostra_quantidade_e_lista(self):
        self.client.force_login(self.u)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()
        r = self.client.get(reverse('callcenter:fila'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['k']['aniversariantes'], 1)
        self.assertContains(r, 'Ana Aniversariante')
        self.assertNotContains(r, 'Bia Outro Mes')
        self.assertNotContains(r, 'Caio Inativo')
        self.assertContains(r, 'Parabenizar')
