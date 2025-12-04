
import models

class StatusEstorno(models.TextChoices):
    PENDENTE = "PENDENTE", "Pendente"
    AUTORIZADO = "AUTORIZADO", "Autorizado"
    NEGADO = "NEGADO", "Negado"

class TefEstornoTransacao(models.Model):
    pagamento = models.ForeignKey("vendas.VendaPagamento", on_delete=models.CASCADE, related_name="estornos")
    filial = models.ForeignKey("filial.Filial", on_delete=models.CASCADE)
    terminal = models.ForeignKey("terminal.Terminal", on_delete=models.CASCADE)
    nsu_original = models.CharField(max_length=20, help_text="NSU da transação original a ser estornada.")
    nsu_estorno = models.CharField(max_length=20, blank=True, null=True, help_text="NSU retornado pelo TEF para o estorno.")
    valor_estorno = models.DecimalField(max_digits=10, decimal_places=2, help_text="Valor do estorno.")
    codigo_retorno = models.CharField(max_length=10, blank=True, null=True, help_text="Código de retorno do TEF para o estorno.")
    mensagem_retorno = models.TextField(blank=True, null=True, help_text="Mensagem de retorno do TEF para o estorno.")
                                        
    venda = models.ForeignKey("vendas.Venda", on_delete=models.CASCADE)
    status = models.CharField(max_length=20, choices=StatusEstorno.choices, default=StatusEstorno.PENDENTE, help_text="Status do estorno TEF.")
    raw_request = models.TextField(blank=True, null=True, help_text="Payload bruto da requisição TEF.")
    raw_response = models.TextField(blank=True, null=True, help_text="Payload bruto da resposta TEF.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tef_estorno_transacao"
        verbose_name = "Estorno TEF"
        verbose_name_plural = "Estornos TEF"

