"""Initial reusable multilingual payment QR phrases."""

from django.db import migrations


STARTER_PHRASES = [('buy-me-a-coffee',
  'Buy Me a Coffee',
  'Invítame a un café',
  'Pague-me um café',
  True,
  False,
  False),
 ('support-my-art',
  'Support My Art',
  'Apoya mi arte',
  'Apoie minha arte',
  True,
  True,
  True),
 ('support-my-work',
  'Support My Work',
  'Apoya mi trabajo',
  'Apoie meu trabalho',
  True,
  True,
  True),
 ('send-a-tip',
  'Send a Tip',
  'Envía una propina',
  'Envie uma gorjeta',
  True,
  False,
  True),
 ('support-me-with-crypto',
  'Support Me with Crypto',
  'Apóyame con criptomonedas',
  'Apoie-me com criptomoedas',
  True,
  False,
  False),
 ('buy-credits-from-creator',
  'Buy Credits From Creator',
  'Compra créditos al creador',
  'Compre créditos do criador',
  True,
  True,
  False),
 ('thank-you-for-your-support',
  'Thank You for Your Support',
  'Gracias por tu apoyo',
  'Agradeço pelo seu apoio',
  False,
  True,
  True),
 ('scan-to-send-payment',
  'Scan to Send Payment',
  'Escanea para enviar el pago',
  'Escaneie para enviar o pagamento',
  False,
  True,
  False),
 ('every-contribution-counts',
  'Every Contribution Counts',
  'Cada aporte cuenta',
  'Cada contribuição conta',
  False,
  True,
  False),
 ('demo-qr-do-not-fund',
  'Demo QR Code — Do Not Fund',
  'Código QR de demostración — No enviar fondos',
  'Código QR de demonstração — Não envie fundos',
  False,
  True,
  False),
 ('pay-me', 'Pay Me!', '¡Págame!', 'Pague-me!', False, False, True),
 ('thank-you', 'Thank You!', '¡Gracias!', 'Agradeço!', False, False, True)]


def seed_payment_qr_presets(apps, schema_editor):
    Preset = apps.get_model("auctions", "PaymentQRPreset")
    database = schema_editor.connection.alias

    for order, row in enumerate(STARTER_PHRASES, start=1):
        slug, en, es, pt, title, subtitle, message = row

        Preset.objects.using(database).get_or_create(
            slug=slug,
            defaults={
                "text_en": en,
                "text_es": es,
                "text_pt": pt,
                "available_for_title": title,
                "available_for_subtitle": subtitle,
                "available_for_bottom_message": message,
                "is_active": True,
                "display_order": order * 10,
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ("auctions", "0145_profile_payment_presets"),
    ]

    operations = [
        migrations.RunPython(
            seed_payment_qr_presets,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
