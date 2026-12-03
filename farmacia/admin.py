from django.contrib import admin

from .models import Devolucao, Dispensacao, ItemDispensacao


class ItemInline(admin.TabularInline):
    model = ItemDispensacao
    extra = 0
    readonly_fields = ['produto', 'lote', 'validade', 'quantidade', 'devolvido', 'movimento']


@admin.register(Dispensacao)
class DispensacaoAdmin(admin.ModelAdmin):
    list_display = ['numero', 'clinica', 'paciente', 'finalidade', 'status', 'data']
    list_filter = ['clinica', 'finalidade', 'status']
    search_fields = ['paciente__nome', 'receita_numero']
    inlines = [ItemInline]


admin.site.register(Devolucao)
