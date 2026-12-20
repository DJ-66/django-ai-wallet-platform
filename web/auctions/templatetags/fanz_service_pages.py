"""Localized public marketing copy for the existing official FANZ AI profiles."""
from django import template
import json

register = template.Library()

SERVICES = json.loads('''{
  "localization": {
    "icon": "🌐",
    "accent": "localization",
    "status": "free",
    "en": [
      "AI Localization",
      "Connect beyond language barriers.",
      "Let your messages and posts reach people in English, Spanish and Portuguese.",
      [
        "Automatic direct-message localization",
        "Post localization for multilingual audiences",
        "Connect with customers in their own language",
        "100% gratis — no separate subscription"
      ],
      "Create your free FANZ account and start communicating with your community."
    ],
    "es": [
      "Localización con IA",
      "Conecta sin barreras de idioma.",
      "Haz que tus mensajes y publicaciones lleguen a personas en inglés, español y portugués.",
      [
        "Localización automática de mensajes directos",
        "Localización de publicaciones para públicos multilingües",
        "Conecta con clientes en su propio idioma",
        "100% gratis — sin suscripción adicional"
      ],
      "Crea tu cuenta gratuita de FANZ y empieza a comunicarte con tu comunidad."
    ],
    "pt": [
      "Localização com IA",
      "Conecte-se sem barreiras de idioma.",
      "Faça suas mensagens e publicações chegarem a pessoas em inglês, espanhol e português.",
      [
        "Localização automática de mensagens diretas",
        "Localização de publicações para públicos multilíngues",
        "Conecte-se com clientes no próprio idioma",
        "100% grátis — sem assinatura adicional"
      ],
      "Crie sua conta gratuita no FANZ e comece a se comunicar com sua comunidade."
    ]
  },
  "autopost": {
    "icon": "🤖",
    "accent": "autopost",
    "status": "soon",
    "en": [
      "AutoPost Pro",
      "Upload your images. AutoPoster does the rest.",
      "From your image library to your published posts, let AutoPoster handle the creative and repetitive work automatically.",
      [
        "Upload your images once and let AutoPoster prepare your posts",
        "AI creates engaging post titles and writes the post content",
        "Automatically attach your preconfigured calls to action (CTAs)",
        "Generate relevant hashtags automatically",
        "Publish automatically and keep your audience engaged"
      ],
      "Planned pricing is per post, with a special Founder rate. Activation is coming soon; purchases and activation are not available yet."
    ],
    "es": [
      "AutoPost Pro",
      "Sube tus imágenes. AutoPoster hace el resto.",
      "Desde tu biblioteca de imágenes hasta tus publicaciones, deja que AutoPoster se encargue del trabajo creativo y repetitivo.",
      [
        "Sube tus imágenes una vez y deja que AutoPoster prepare tus publicaciones",
        "La IA crea títulos atractivos y redacta el contenido",
        "Adjunta automáticamente tus llamadas a la acción (CTA) preconfiguradas",
        "Genera hashtags relevantes automáticamente",
        "Publica de forma automática y mantén activa a tu audiencia"
      ],
      "El precio previsto es por publicación, con una tarifa especial para cuentas Founder. La activación estará disponible próximamente; aún no se puede comprar ni activar."
    ],
    "pt": [
      "AutoPost Pro",
      "Envie suas imagens. O AutoPoster faz o resto.",
      "Da sua biblioteca de imagens às suas publicações, deixe o AutoPoster cuidar automaticamente do trabalho criativo e repetitivo.",
      [
        "Envie suas imagens uma vez e deixe o AutoPoster preparar suas publicações",
        "A IA cria títulos atraentes e escreve o conteúdo",
        "Anexe automaticamente suas chamadas para ação (CTAs) pré-configuradas",
        "Gere hashtags relevantes automaticamente",
        "Publique automaticamente e mantenha seu público engajado"
      ],
      "O preço previsto é por publicação, com uma tarifa especial para contas Founder. A ativação estará disponível em breve; ainda não é possível comprar nem ativar."
    ]
  },
  "alltags": {
    "icon": "#",
    "accent": "alltags",
    "status": "details",
    "en": [
      "#allTags",
      "Help more people discover you.",
      "Make your content part of relevant conversations across FANZ.",
      [
        "Promote content through relevant topics",
        "Help interested audiences find your profile",
        "Build a recognizable presence around your interests"
      ],
      "Create your FANZ profile and publish content. Service-specific access details will be announced here."
    ],
    "es": [
      "#allTags",
      "Ayuda a más personas a descubrirte.",
      "Haz que tu contenido forme parte de conversaciones relevantes en FANZ.",
      [
        "Promociona contenido con temas relevantes",
        "Ayuda al público interesado a encontrar tu perfil",
        "Construye una presencia reconocible en torno a tus intereses"
      ],
      "Crea tu perfil de FANZ y publica contenido. Aquí anunciaremos los detalles de acceso al servicio."
    ],
    "pt": [
      "#allTags",
      "Ajude mais pessoas a descobrir você.",
      "Faça seu conteúdo participar de conversas relevantes no FANZ.",
      [
        "Promova conteúdo com temas relevantes",
        "Ajude públicos interessados a encontrar seu perfil",
        "Construa uma presença reconhecível em torno de seus interesses"
      ],
      "Crie seu perfil no FANZ e publique conteúdo. Os detalhes de acesso ao serviço serão anunciados aqui."
    ]
  },
  "business": {
    "icon": "🏢",
    "accent": "business",
    "status": "business",
    "en": [
      "Biz Listings + Updates",
      "Give your business a place to grow.",
      "Showcase your business, reach customers and share what is new.",
      [
        "Introduce your business to the FANZ community",
        "Share business news and updates",
        "Help customers discover your products and services"
      ],
      "Create a FANZ account or open your business dashboard if you already have one."
    ],
    "es": [
      "Negocios + Actualizaciones",
      "Dale a tu negocio un lugar para crecer.",
      "Destaca tu negocio, llega a clientes y comparte tus novedades.",
      [
        "Presenta tu negocio a la comunidad FANZ",
        "Comparte noticias y novedades de tu negocio",
        "Ayuda a los clientes a descubrir tus productos y servicios"
      ],
      "Crea una cuenta de FANZ o abre tu panel de negocios si ya tienes una."
    ],
    "pt": [
      "Empresas + Atualizações",
      "Dê à sua empresa um lugar para crescer.",
      "Destaque sua empresa, alcance clientes e compartilhe novidades.",
      [
        "Apresente sua empresa à comunidade FANZ",
        "Compartilhe notícias e novidades da empresa",
        "Ajude clientes a descobrir seus produtos e serviços"
      ],
      "Crie uma conta no FANZ ou abra seu painel de empresas se já tiver uma."
    ]
  },
  "addons": {
    "icon": "🧩",
    "accent": "addons",
    "status": "details",
    "en": [
      "FANZ Addons",
      "More ways to build your business.",
      "Explore extra tools designed to complement your FANZ presence.",
      [
        "Discover tools for your business needs",
        "Learn how addons can complement your profile",
        "Find product-specific information as it becomes available"
      ],
      "Browse FANZ AI services. Addon availability, pricing and activation details will be published here."
    ],
    "es": [
      "Complementos FANZ",
      "Más formas de desarrollar tu negocio.",
      "Explora herramientas adicionales diseñadas para complementar tu presencia en FANZ.",
      [
        "Descubre herramientas para las necesidades de tu negocio",
        "Conoce cómo los complementos pueden mejorar tu perfil",
        "Encuentra información de cada producto a medida que esté disponible"
      ],
      "Explora los servicios de FANZ AI. Aquí publicaremos la disponibilidad, los precios y la activación de los complementos."
    ],
    "pt": [
      "Complementos FANZ",
      "Mais maneiras de desenvolver sua empresa.",
      "Explore ferramentas adicionais para complementar sua presença no FANZ.",
      [
        "Descubra ferramentas para as necessidades da sua empresa",
        "Saiba como os complementos podem melhorar seu perfil",
        "Encontre informações de cada produto conforme estiver disponível"
      ],
      "Explore os serviços do FANZ AI. A disponibilidade, preços e ativação dos complementos serão publicados aqui."
    ]
  },
  "premium": {
    "icon": "🔓",
    "accent": "premium",
    "status": "creator",
    "en": [
      "FANZ Premium",
      "Your creativity. Your price.",
      "Any creator can offer exclusive content and charge fans to unlock their posts on FANZ.",
      [
        "Set your own unlock price for premium posts",
        "Monetize images, videos, audio and albums",
        "Offer eBooks, audiobooks and other exclusive content",
        "Receive tips from fans who want to support your work",
        "Earn likes and build a closer relationship with your audience"
      ],
      "Create your FANZ creator profile, publish your content and choose a premium unlock price when you want to charge for access. Fans can unlock your posts, tip and like your work."
    ],
    "es": [
      "FANZ Premium",
      "Tu creatividad. Tu precio.",
      "Cualquier creador puede ofrecer contenido exclusivo y cobrar a sus seguidores por desbloquear sus publicaciones en FANZ.",
      [
        "Fija tu propio precio para desbloquear publicaciones premium",
        "Monetiza imágenes, videos, audio y álbumes",
        "Ofrece eBooks, audiolibros y otro contenido exclusivo",
        "Recibe propinas de seguidores que quieran apoyar tu trabajo",
        "Recibe Me gusta y fortalece la relación con tu audiencia"
      ],
      "Crea tu perfil de creador en FANZ, publica tu contenido y elige un precio de desbloqueo cuando quieras cobrar por el acceso. Tus seguidores pueden desbloquear tus publicaciones, dar propinas y Me gusta."
    ],
    "pt": [
      "FANZ Premium",
      "Sua criatividade. Seu preço.",
      "Qualquer criador pode oferecer conteúdo exclusivo e cobrar dos fãs para desbloquear suas publicações no FANZ.",
      [
        "Defina seu próprio preço para desbloquear publicações premium",
        "Monetize imagens, vídeos, áudio e álbuns",
        "Ofereça eBooks, audiolivros e outros conteúdos exclusivos",
        "Receba gorjetas de fãs que querem apoiar seu trabalho",
        "Receba curtidas e fortaleça sua relação com o público"
      ],
      "Crie seu perfil de criador no FANZ, publique seu conteúdo e escolha um preço de desbloqueio quando quiser cobrar pelo acesso. Seus fãs podem desbloquear suas publicações, dar gorjetas e curtir seu trabalho."
    ]
  },
  "diehard": {
    "icon": "♥",
    "accent": "diehard",
    "status": "details",
    "en": [
      "DieHard",
      "Build a community that stays.",
      "Turn casual followers into a community of people who truly support your work.",
      [
        "Connect with your most loyal followers",
        "Develop meaningful relationships with your audience",
        "Give supporters a reason to stay connected"
      ],
      "Build your community with a FANZ profile. Information about DieHard access will be available here."
    ],
    "es": [
      "DieHard",
      "Construye una comunidad que se quede.",
      "Convierte seguidores ocasionales en una comunidad de personas que realmente apoyan tu trabajo.",
      [
        "Conecta con tus seguidores más fieles",
        "Desarrolla relaciones significativas con tu público",
        "Dale a tus seguidores una razón para seguir conectados"
      ],
      "Construye tu comunidad con un perfil de FANZ. Aquí encontrarás información sobre el acceso a DieHard."
    ],
    "pt": [
      "DieHard",
      "Construa uma comunidade que permanece.",
      "Transforme seguidores ocasionais em uma comunidade de pessoas que realmente apoiam seu trabalho.",
      [
        "Conecte-se com seus seguidores mais fiéis",
        "Desenvolva relações significativas com seu público",
        "Dê aos apoiadores um motivo para continuar conectados"
      ],
      "Construa sua comunidade com um perfil no FANZ. As informações sobre o acesso ao DieHard estarão disponíveis aqui."
    ]
  }
}''')


PUBLIC_AUTOPOST_COPY = {
    "en": {
        "benefits": [
            "Upload your images once and let AutoPoster prepare your posts",
            "AI creates post titles and content in your selected personality",
            "Automatically attach your configured calls to action (CTAs)",
            "Rotate images and your approved hashtags automatically",
            "Publish in English, Spanish and Portuguese",
            "Pause or resume whenever you want",
        ],
        "access": (
            "One automatic post every 24 hours. No upfront payment. "
            "Pay only for successful publications. Choose Friendly, "
            "Flirty, Snarky, Savage or Dominatrix, upload your images "
            "and authorize AutoPoster in your account."
        ),
    },
    "es": {
        "benefits": [
            "Sube tus imágenes una vez y deja que AutoPoster prepare tus publicaciones",
            "La IA crea títulos y contenido con la personalidad que elijas",
            "Adjunta automáticamente tus llamadas a la acción (CTA)",
            "Alterna tus imágenes y hashtags aprobados automáticamente",
            "Publica en inglés, español y portugués",
            "Pausa o reanuda cuando quieras",
        ],
        "access": (
            "Una publicación automática cada 24 horas. Sin pago inicial. "
            "Paga solo por publicaciones exitosas. Elige una personalidad, "
            "sube tus imágenes y autoriza AutoPoster en tu cuenta."
        ),
    },
    "pt": {
        "benefits": [
            "Envie suas imagens uma vez e deixe o AutoPoster preparar suas publicações",
            "A IA cria títulos e conteúdo com a personalidade escolhida",
            "Anexe automaticamente suas chamadas para ação (CTAs)",
            "Alterne suas imagens e hashtags aprovadas automaticamente",
            "Publique em inglês, espanhol e português",
            "Pause ou retome quando quiser",
        ],
        "access": (
            "Uma publicação automática a cada 24 horas. Sem pagamento inicial. "
            "Pague somente por publicações bem-sucedidas. Escolha uma personalidade, "
            "envie suas imagens e autorize o AutoPoster na sua conta."
        ),
    },
}


@register.simple_tag
def fanz_service_page(username, language, is_platform_account):
    """Never show service marketing on a regular user's profile."""
    if not is_platform_account:
        return None
    service = SERVICES.get(str(username).casefold())
    if not service:
        return None
    title, headline, summary, benefits, access = service.get(language, service["en"])
    status = service["status"]

    if service["accent"] == "autopost":
        from auctions.ai_services.autopost_public_enrollment import (
            public_enrollment_enabled,
        )

        if public_enrollment_enabled():
            public_copy = PUBLIC_AUTOPOST_COPY.get(
                language, PUBLIC_AUTOPOST_COPY["en"]
            )
            benefits = list(public_copy["benefits"])
            access = public_copy["access"]
            status = "available"

    return {
        "title": title, "headline": headline, "summary": summary,
        "benefits": benefits, "access": access, "icon": service["icon"],
        "accent": service["accent"], "status": status,
    }
