import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from contas.models import Clinica, Perfil, Usuario, Vinculo

MEDIA_TESTE = tempfile.mkdtemp()


def imagem(nome='foto.png'):
    buf = io.BytesIO()
    Image.new('RGB', (10, 10), 'red').save(buf, 'PNG')
    return SimpleUploadedFile(nome, buf.getvalue(), content_type='image/png')


@override_settings(MEDIA_ROOT=MEDIA_TESTE)
class FotoUsuarioTests(TestCase):
    """Cadastro de usuário: enviar, manter, trocar e remover a foto."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TESTE, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Clínica Teste')
        cls.perfil = Perfil.objects.create(clinica=cls.clinica, nome='Admin', permissoes={'administrativo': 'editar'})
        cls.admin = Usuario.objects.create_user('admin1', password='x')
        Vinculo.objects.create(usuario=cls.admin, clinica=cls.clinica, perfil=cls.perfil)

    def setUp(self):
        self.client.force_login(self.admin)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()

    def _dados(self, **extra):
        return {'username': 'novo', 'first_name': 'Novo', 'perfil': self.perfil.pk, 'ativo': 'on', **extra}

    def test_cria_com_foto_mantem_troca_e_remove(self):
        r = self.client.post(reverse('contas:usuario_novo'), self._dados(senha='123456', foto=imagem()))
        self.assertRedirects(r, reverse('contas:usuarios'), fetch_redirect_response=False)
        u = Usuario.objects.get(username='novo')
        self.assertTrue(u.foto.name.startswith('usuarios/'))
        primeira = u.foto.path
        vinculo = Vinculo.objects.get(usuario=u)
        editar = reverse('contas:usuario_editar', args=[vinculo.pk])

        self.client.post(editar, self._dados())  # sem mexer na foto
        u.refresh_from_db()
        self.assertEqual(u.foto.path, primeira)

        self.client.post(editar, self._dados(foto=imagem('outra.png')))  # troca: apaga o arquivo antigo
        u.refresh_from_db()
        self.assertNotEqual(u.foto.path, primeira)
        self.assertFalse(shutil.os.path.exists(primeira))

        segunda = u.foto.path
        self.client.post(editar, self._dados(**{'foto-clear': 'on'}))  # "Limpar"
        u.refresh_from_db()
        self.assertFalse(u.foto)
        self.assertFalse(shutil.os.path.exists(segunda))

    def test_arquivo_que_nao_e_imagem_e_recusado(self):
        falso = SimpleUploadedFile('x.png', b'nao sou imagem', content_type='image/png')
        r = self.client.post(reverse('contas:usuario_novo'), self._dados(senha='123456', foto=falso))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Usuario.objects.filter(username='novo').exists())
