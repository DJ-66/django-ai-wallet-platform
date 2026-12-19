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
      "Stay present. Publish smarter.",
      "Keep your audience engaged with planned, automated publishing.",
      [
        "Plan a consistent posting schedule",
        "Reduce repetitive publishing tasks",
        "Build a more regular presence on FANZ"
      ],
      "Activation is coming soon. You cannot purchase or activate the service from this page yet."
    ],
    "es": [
      "AutoPost Pro",
      "Mantén tu presencia. Publica mejor.",
      "Mantén a tu audiencia activa con publicaciones planificadas y automatizadas.",
      [
        "Planifica un calendario de publicaciones constante",
        "Reduce las tareas repetitivas de publicación",
        "Construye una presencia más regular en FANZ"
      ],
      "La activación estará disponible próximamente. Aún no puedes comprar ni activar el servicio desde esta página."
    ],
    "pt": [
      "AutoPost Pro",
      "Mantenha sua presença. Publique melhor.",
      "Mantenha seu público engajado com publicações planejadas e automatizadas.",
      [
        "Planeje uma frequência de publicações consistente",
        "Reduza tarefas repetitivas de publicação",
        "Construa uma presença mais regular no FANZ"
      ],
      "A ativação estará disponível em breve. Ainda não é possível comprar ou ativar o serviço nesta página."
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
    "status": "details",
    "en": [
      "FANZ Premium",
      "Turn creativity into opportunity.",
      "Give your most dedicated fans a reason to explore your exclusive content.",
      [
        "Showcase exclusive work",
        "Create new opportunities to earn from your creativity",
        "Build a closer connection with your audience"
      ],
      "Set up your creator profile on FANZ. Premium access and product-specific terms will be explained here."
    ],
    "es": [
      "FANZ Premium",
      "Convierte la creatividad en oportunidades.",
      "Dale a tus seguidores más fieles un motivo para explorar tu contenido exclusivo.",
      [
        "Destaca tu trabajo exclusivo",
        "Crea nuevas oportunidades de ingresos con tu creatividad",
        "Construye una conexión más cercana con tu público"
      ],
      "Crea tu perfil de creador en FANZ. Aquí explicaremos el acceso a Premium y sus condiciones específicas."
    ],
    "pt": [
      "FANZ Premium",
      "Transforme criatividade em oportunidades.",
      "Dê aos seus fãs mais dedicados um motivo para explorar seu conteúdo exclusivo.",
      [
        "Destaque seu trabalho exclusivo",
        "Crie novas oportunidades de renda com sua criatividade",
        "Construa uma conexão mais próxima com seu público"
      ],
      "Crie seu perfil de criador no FANZ. O acesso ao Premium e seus termos específicos serão explicados aqui."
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

@register.simple_tag
def fanz_service_page(username, language, is_platform_account):
    """Never show service marketing on a regular user's profile."""
    if not is_platform_account:
        return None
    service = SERVICES.get(str(username).casefold())
    if not service:
        return None
    title, headline, summary, benefits, access = service.get(language, service["en"])
    return {
        "title": title, "headline": headline, "summary": summary,
        "benefits": benefits, "access": access, "icon": service["icon"],
        "accent": service["accent"], "status": service["status"],
    }
