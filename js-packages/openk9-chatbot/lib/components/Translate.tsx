import { useLanguage } from "./useLanguage";

export function Translate({ label }: { label: TranslationKey }): string {
  const { language } = useLanguage();
  const htmlLang = language as Language;
  const translation = translations[label]?.[htmlLang];
  return translation || label;
}

const translations: {
  [key in TranslationKey]: { [lang in Language]?: string };
} = {
  closeChatbot: {
    it_IT: "Chiudi il chatbot",
    en_US: "Close the chatbot",
    fr_FR: "Fermez le chatbot",
    es_ES: "Cerrar el chatbot",
    de_DE: "Schließen Sie den Chatbot",
  },
  openChatbot: {
    it_IT: "Apri il chatbot",
    en_US: "Open the chatbot",
    fr_FR: "Ouvrir le chatbot",
    es_ES: "Abrir el chatbot",
    de_DE: "Öffnen Sie den Chatbot",
  },
  clearChat: {
    it_IT: "Svuota la chat",
    en_US: "Clear the chat",
    fr_FR: "Effacer le chat",
    es_ES: "Borrar el chat",
    de_DE: "Leeren Sie den Chat",
  },
  startQuestion: {
    it_IT: "Fai partire una domanda",
    en_US: "Start a question",
    fr_FR: "Commencez une question",
    es_ES: "Iniciar una pregunta",
    de_DE: "Starten Sie eine Frage",
  },
  // whole sentences, with or without the time: the word order differs by
  // language, so the time cannot just be appended
  youSendMessage: {
    it_IT: "tu hai mandato un messaggio",
    en_US: "you sent a message",
    fr_FR: "vous avez envoyé un message",
    es_ES: "tú enviaste un mensaje",
    de_DE: "du hast eine Nachricht gesendet",
  },
  youSendMessageAt: {
    it_IT: "tu hai mandato un messaggio alle {time}",
    en_US: "you sent a message at {time}",
    fr_FR: "vous avez envoyé un message à {time}",
    es_ES: "tú enviaste un mensaje a las {time}",
    de_DE: "du hast um {time} eine Nachricht gesendet",
  },
  // `{name}` is replaced by the caller with the name of the chatbot
  sendMessage: {
    it_IT: "{name} ha mandato un messaggio",
    en_US: "{name} sent a message",
    fr_FR: "{name} a envoyé un message",
    es_ES: "{name} envió un mensaje",
    de_DE: "{name} hat eine Nachricht gesendet",
  },
  sendMessageAt: {
    it_IT: "{name} ha mandato un messaggio alle {time}",
    en_US: "{name} sent a message at {time}",
    fr_FR: "{name} a envoyé un message à {time}",
    es_ES: "{name} envió un mensaje a las {time}",
    de_DE: "{name} hat um {time} eine Nachricht gesendet",
  },
  customPlaceholder: {
    it_IT: "scrivi il tuo messaggio...",
    en_US: "write your message...",
    fr_FR: "écris ton message...",
    es_ES: "escribe tu mensaje...",
    de_DE: "Schreiben Sie Ihre Nachricht...",
  },
  searchLabel: {
    it_IT: "Cerca nel chatbot",
    en_US: "Search in the chatbot",
    fr_FR: "Rechercher dans le chatbot",
    es_ES: "Buscar en el chatbot",
    de_DE: "Im Chatbot suchen",
  },
};

type Language = "it_IT" | "en_US" | "fr_FR" | "es_ES" | "de_DE";

type TranslationKey =
  | "closeChatbot"
  | "openChatbot"
  | "clearChat"
  | "startQuestion"
  | "youSendMessage"
  | "youSendMessageAt"
  | "sendMessage"
  | "sendMessageAt"
  | "customPlaceholder"
  | "searchLabel";
