import { getLanguage } from "obsidian";

const FR = {
    "Shared canvases": "Canvas partagés",
    "Open a shared canvas": "Ouvrir un canvas partagé",
    "Search a canvas": "Chercher un canvas",
    "not in this vault, opens in Odoo": "absent de ce coffre, s’ouvre dans Odoo",
    "Collaborate live": "Collaborer en direct",
    "Open with Obsidian’s own canvas": "Ouvrir avec le canvas d’Obsidian",
    "Open in Odoo": "Ouvrir dans Odoo",
    "Open without live editing": "Ouvrir sans le direct",
    "Try again": "Réessayer",
    "Odoo does not answer at %s. Trying again every few seconds.": "Odoo ne répond pas sur %s. Nouvel essai toutes les quelques secondes.",
    "Link this vault to Odoo to open the canvas with the others.": "Reliez ce coffre à Odoo pour ouvrir ce canvas avec les autres.",
    "Link to Odoo": "Relier à Odoo",
    "Link again": "Relier de nouveau",
    "Unlink": "Délier",
    "You do not have access to this canvas in Odoo.": "Vous n’avez pas accès à ce canvas dans Odoo.",
    "This canvas is no longer shared in Odoo.": "Ce canvas n’est plus partagé dans Odoo.",
    "Confirm in your browser, then come back here.": "Confirmez dans votre navigateur, puis revenez ici.",
    "Start linking from the USL Canvas settings.": "Lancez la liaison depuis les réglages de USL Canvas.",
    "This vault is now linked to another Odoo or another person.": "Ce coffre est maintenant relié à un autre Odoo ou à une autre personne.",
    "Changes that %s has not received wait on this device. Link this vault to it again, as the same person, to send them.":
        "Des modifications que %s n’a pas reçues attendent sur cet appareil. Reliez de nouveau ce coffre à cette adresse, avec la même personne, pour les envoyer.",
    "Obsidian is linked to Odoo as %s.": "Obsidian est relié à Odoo en tant que %s.",
    "“%s” is not in this vault.": "« %s » n’est pas dans ce coffre.",
    "Odoo address": "Adresse d’Odoo",
    "Changing it removes the current link.": "La changer supprime la liaison actuelle.",
    "Account": "Compte",
    "Not linked yet. Once linked, shared canvases open live and links to Odoo show their record.":
        "Pas encore relié. Une fois relié, les canvas partagés s’ouvrent en direct et les liens vers Odoo montrent leur fiche.",
    "Linked as %s. The key stays on this device; you can revoke it in Odoo, in your preferences.":
        "Relié en tant que %s. La clé reste sur cet appareil. Vous pouvez la révoquer dans Odoo, dans vos préférences.",
    "Changes not sent": "Modifications non envoyées",
    "You can no longer change a shared canvas. What you wrote is in “%s”.": "Vous ne pouvez plus modifier un canvas partagé. Ce que vous avez écrit est dans « %s ».",
};

export const t = (text, value) => {
    const found = t.lang().startsWith("fr") ? FR[text] || text : text;
    return value === undefined ? found : found.replace("%s", value);
};
t.lang = getLanguage;
