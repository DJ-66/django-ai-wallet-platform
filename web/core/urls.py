
from django.contrib import admin
from django.http import HttpResponse
from core.views import current_page_qr
from django.urls import path, include
from django.views.generic import RedirectView
from django.contrib.auth import views as auth_views
from auctions.views import activate_view
from auctions import views as auction_views
from auctions import btc_forever_views
from auctions import btc_forever_sui_checkout_views
from django.shortcuts import redirect
from django.utils.translation import get_language_from_request

def legacy_user_profile_redirect(request, username):
    return redirect("public_profile_root", username=username, permanent=True)

def home(request):
    lang = request.GET.get("lang") or get_language_from_request(request)

    is_spanish = lang and lang.startswith("es")
    is_portuguese = lang and lang.startswith("pt")

    if is_spanish:
        title_line = "Economía de Creadores ✦ Amigos IA ✦ Subastas de Centavos"
        create = "Crear."
        connect = "Conectar."
        monetize = "Monetizar!"
        feed = "Explorar Feed"
        signup = "Registrarse"
        login = "Iniciar sesión"
        html_lang = "es"
        privacy = "Política de privacidad"
        terms = "Términos de servicio"
        purpose = 'FANZ es una plataforma comunitaria multilingüe para personas de 18 años o más que conecta a creadores, fans y negocios mediante contenido social, comercio digital, compañeros de IA y eventos locales.'
        google_notice = 'El inicio de sesión con Google es opcional. FANZ utiliza tu correo electrónico y la información básica de tu perfil de Google para crear o vincular tu cuenta, autenticarte y proteger el acceso.'
        safety_notice = 'FANZ prohíbe las imágenes íntimas no consentidas, incluidas las generadas por IA, y no utiliza las API de Google con esos fines.'

    elif is_portuguese:
        title_line = (
            "Economia dos Criadores ✦ Amigos de IA ✦ "
            "Leilões de Centavos"
        )
        create = "Criar."
        connect = "Conectar."
        monetize = "Monetizar!"
        feed = "Explorar Feed"
        signup = "Cadastrar-se"
        login = "Entrar"
        html_lang = "pt"
        privacy = "Política de privacidade"
        terms = "Termos de serviço"
        purpose = 'FANZ é uma plataforma comunitária multilíngue para pessoas com 18 anos ou mais que conecta criadores, fãs e empresas por meio de conteúdo social, comércio digital, companheiros de IA e eventos locais.'
        google_notice = 'O login com o Google é opcional. O FANZ utiliza seu e-mail e as informações básicas do seu perfil do Google para criar ou vincular sua conta, autenticar você e proteger o acesso.'
        safety_notice = 'O FANZ proíbe imagens íntimas não consensuais, inclusive as geradas por IA, e não utiliza as APIs do Google para esses fins.'

    else:
        title_line = "Creator Economy ✦ AI Friends ✦ Penny Auctions"
        create = "Create."
        connect = "Connect."
        monetize = "Monetize!"
        feed = "Explore Feed"
        signup = "Sign Up"
        login = "Login"
        html_lang = "en"
        privacy = "Privacy Policy"
        terms = "Terms of Service"
        purpose = 'FANZ is an adults-only (18+) multilingual community platform connecting creators, fans and businesses through social content, digital commerce, AI companions and local events.'
        google_notice = 'Google Sign-In is optional. FANZ uses your Google email address and basic profile information to create or link your account, authenticate you and protect account access.'
        safety_notice = 'FANZ prohibits non-consensual intimate imagery, including AI-generated imagery, and does not use Google APIs for such purposes.'

    return HttpResponse(f"""
<!DOCTYPE html>
<html lang="{html_lang}">
<head>
<meta name="google" content="notranslate">
<meta name="robots" content="notranslate">
  <title>Fanz.to</title>
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="icon"
      href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>🤩</text></svg>">
<style>
body {{
    box-sizing: border-box;
    min-height: 100vh;
    min-height: 100svh;
    margin: 0;
    display: flex;
    flex-direction: column;
}}

.legal-footer {{
    margin-top: auto;
    padding-top: 36px;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 12px;
    font-size: 14px;
}}

.legal-links {{
    display: flex;
    justify-content: center;
    flex-wrap: wrap;
    gap: 8px 14px;
}}

.legal-copy {{
    max-width: 720px;
    color: #d0d4e8;
    line-height: 1.5;
    overflow-wrap: anywhere;
}}

.legal-copy p {{
    margin: 0 0 8px;
}}

.legal-copy p:last-child {{
    margin-bottom: 0;
}}

.legal-footer a {{
    color: #d0d4e8;
    text-decoration: underline;
}}

.legal-footer a:hover {{
    color: white;
}}

.hero-logo {{
    text-align: center;
}}

.hero-emoji {{
    display: block;
    font-size: 4rem;
    margin-bottom: 10px;
}}

.lang-pills {{
    position: absolute;
    top: 15px;
    right: 15px;
    z-index: 1000;
}}

.lang-pill {{
    display: inline-block;
    padding: 6px 10px;
    margin: 0 2px;
    border-radius: 999px;
    background: rgba(255,255,255,.12);
    color: white;
    text-decoration: none;
    font-weight: 600;
    font-size: 0.85rem;
}}

.lang-pill:hover {{
    background: rgba(255,255,255,.22);
}}

.flag-svg {{
    display: inline-block;
    width: 18px;
    height: 12px;
    margin-right: 6px;
    border-radius: 3px;
    background-size: cover;
    background-position: center;
    vertical-align: -1px;
}}

.flag-us {{
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 7410 3900'%3E%3Crect width='7410' height='3900' fill='%23b22234'/%3E%3Cpath d='M0 450h7410v300H0zm0 600h7410v300H0zm0 600h7410v300H0zm0 600h7410v300H0zm0 600h7410v300H0zm0 600h7410v300H0' fill='%23fff'/%3E%3Crect width='2964' height='2100' fill='%233c3b6e'/%3E%3C/svg%3E");
}}

.flag-py {{
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 5 3'%3E%3Cpath fill='%23d52b1e' d='M0 0h5v1H0z'/%3E%3Cpath fill='%23fff' d='M0 1h5v1H0z'/%3E%3Cpath fill='%2300338e' d='M0 2h5v1H0z'/%3E%3C/svg%3E");
}}

.flag-br {{
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 720 504'%3E%3Crect width='720' height='504' fill='%23009c3b'/%3E%3Cpath d='M360 42 678 252 360 462 42 252Z' fill='%23ffdf00'/%3E%3Ccircle cx='360' cy='252' r='92' fill='%23002776'/%3E%3C/svg%3E");
}}

</style>
</head>
<body style="font-family:Arial,sans-serif;text-align:center;padding:60px 20px;background:#0f1020;color:white;">
  <div class="lang-pills">
  <a href="/?lang=es" class="lang-pill">
    <span class="flag-svg flag-py"></span> ES
  </a>

  <a href="/?lang=pt" class="lang-pill">
    <span class="flag-svg flag-br"></span> PT
  </a>

  <a href="/?lang=en" class="lang-pill">
    <span class="flag-svg flag-us"></span> EN
  </a>
</div>

  <main>
  <div class="hero-logo">
      <span class="hero-emoji">🤩</span>
  </div>

  <h1 style="font-size:80px;margin-bottom:10px;">Fanz.to</h1>
  <h2 style="font-weight:400;margin-bottom:20px;">{title_line}</h2>

  <p style="font-size:28px;line-height:1.4;margin-bottom:36px;">
   🤔💭 {create}<br>
   𐦂𖨆𐀪𖠋 {connect}<br>
   💰❤️ {monetize}
  </p>

  <p>
    <a href="/auctions/feed/" style="display:inline-block;margin:8px;padding:14px 22px;background:#6c5ce7;color:white;text-decoration:none;border-radius:10px;">{feed}</a>
    <a href="/auctions/signup/" style="display:inline-block;margin:8px;padding:14px 22px;background:#00b894;color:white;text-decoration:none;border-radius:10px;">{signup}</a>
    <a href="/accounts/login/" style="display:inline-block;margin:8px;padding:14px 22px;background:#8e24aa;color:white;text-decoration:none;border-radius:10px;">{login}</a>
  </p>
  </main>

  <footer class="legal-footer">
    <div class="legal-links">
      <a href="/PrivacyPolicy/?lang={html_lang}">{privacy}</a>
      <span aria-hidden="true">|</span>
      <a href="/TOS/?lang={html_lang}">{terms}</a>
    </div>
    <div class="legal-copy">
      <p>{purpose}</p>
      <p>{google_notice}</p>
      <p>{safety_notice}</p>
    </div>
  </footer>
</body>
</html>
""")


urlpatterns = [
    path("", home),

    path(
    "qr/",
    current_page_qr,
    name="current_page_qr",
    ),

    path("admin/", admin.site.urls),
    path("b/", include("businesses.urls")),

    # FANZ owns the canonical public signup workflow. Keep allauth
    # login/social routes, but do not allow its generic signup view
    # to bypass FANZ username reservation and activation rules.
    path(
        "accounts/signup/",
        RedirectView.as_view(
            pattern_name="signup",
            permanent=False,
        ),
    ),
    path("accounts/", include("allauth.urls")),
    path("auctions/", include("auctions.urls")),
    path("u/<str:username>/", legacy_user_profile_redirect, name="legacy_public_profile"),
    path('login/', auth_views.LoginView.as_view(
        template_name='auth/login.html'
    ), name='login'),

    path('logout/', auth_views.LogoutView.as_view(
        next_page='login'
    ), name='logout'),

    # ✅ ADD THIS
    path("activate/<uidb64>/<token>/", activate_view, name="activate"),
    path("ai/", include("auctions.ai_urls")),
    path("sui/coin-bakery/", auction_views.sui_coin_bakery, name="sui_coin_bakery"),
    path("BTC/", btc_forever_views.storefront, name="btc_forever"),
    path("BTC/preview/", btc_forever_views.preview_message, name="btc_forever_preview"),
    path("BTC/review/", btc_forever_views.submit_review, name="btc_forever_review"),
    path("BTC/checkout/", btc_forever_views.submit_direct_checkout, name="btc_forever_checkout"),
    path(
        "BTC/order/<uuid:order_id>/sui/begin/",
        btc_forever_sui_checkout_views.begin_wallet_payment,
        name="btc_forever_sui_begin",
    ),
    path(
        "BTC/order/<uuid:order_id>/sui/proof/",
        btc_forever_sui_checkout_views.wallet_payment_proof,
        name="btc_forever_sui_proof",
    ),
    path(
        "BTC/order/<uuid:order_id>/sui/verify/",
        btc_forever_sui_checkout_views.verify_wallet_payment,
        name="btc_forever_sui_verify",
    ),
    path("BTC/order/<uuid:order_id>/", btc_forever_views.order_status, name="btc_forever_order"),
    path("BTC/receipt/<str:txid>/", btc_forever_views.receipt, name="btc_forever_receipt"),
    path("<str:username>/", auction_views.public_profile, name="public_profile_root"),

]

