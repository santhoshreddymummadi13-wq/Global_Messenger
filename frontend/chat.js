import { api, ApiError } from "./api.js";
import { HISTORY_PAGE_SIZE, SUPPORTED_REACTIONS } from "./config.js";
import { icon } from "./icons.js";
import { ConversationSocket } from "./realtime.js";
import {
  escapeHtml,
  formatFileSize,
  formatTime,
  initials,
  showToast,
} from "./utils.js";

function avatarToneClass(value) {
  const score = [...String(value || "")].reduce(
    (total, character) => total + character.charCodeAt(0),
    0,
  );
  return `avatar-tone-${score % 6}`;
}

export function mountChat(root, currentUser, onLogout, onAccountDeleted = onLogout) {
  let conversations = [];
  let selectedConversation = null;
  let messages = [];
  let socket = null;
  let replyTarget = null;
  let typingTimer = null;
  let isTyping = false;
  let loadingHistory = false;
  let groupSearchTimer = null;
  let contactSearchTimer = null;
  let socketHasConnected = false;
  let activeFilter = "all";
  const presence = new Map();
  const receipts = new Map();
  const previewUrls = new Map();
  const selfAvatarTone = avatarToneClass(currentUser.username);

  root.innerHTML = `
    <div class="app-shell" id="app-shell">
      <nav class="navigation-rail" aria-label="Main navigation">
        <div class="navigation-items">
          <button class="nav-item is-active" type="button" aria-label="Chats"
            title="Chats" data-tooltip="Chats">${icon("messages")}</button>
          <button class="nav-item" type="button" aria-label="Calls" title="Calls"
            data-tooltip="Calls">${icon("phone")}</button>
          <button class="nav-item" type="button" aria-label="Status" title="Status"
            data-tooltip="Status">${icon("activity")}</button>
          <button class="nav-item" type="button" aria-label="Communities"
            title="Communities" data-tooltip="Communities">${icon("users")}</button>
        </div>
        <div class="navigation-bottom">
          <button class="nav-item" type="button" aria-label="Settings"
            title="Settings" data-tooltip="Settings">${icon("settings")}</button>
          <button class="nav-profile avatar-self ${selfAvatarTone}" id="account-menu-button"
            type="button" title="Account options" aria-label="Account options"
            data-tooltip="Account">
            ${escapeHtml(initials(currentUser.username))}
            <span class="avatar-presence" aria-hidden="true"></span>
          </button>
        </div>
      </nav>
      <aside class="sidebar">
        <div class="sidebar-top">
          <a class="brand-lockup" href="#" aria-label="Global Messenger home">
            <span class="brand-mark brand-mark-small" aria-hidden="true">G</span>
            <span><strong>Global Messenger</strong></span>
          </a>
          <div class="sidebar-header-actions">
            <button class="icon-button" id="new-chat-button" type="button"
              title="New chat" aria-label="New chat">${icon("edit")}</button>
            <button class="icon-button" id="new-group-button" type="button"
              title="New group" aria-label="New group">${icon("userPlus")}</button>
          </div>
        </div>
        <label class="search-box" for="people-search">
          ${icon("search", "search-icon")}
          <input id="people-search" type="search"
            placeholder="Search or start a new chat"
            autocomplete="off">
        </label>
        <div class="people-results" id="people-results" hidden></div>
        <div class="conversation-filters" role="group" aria-label="Filter conversations">
          <button class="filter-chip is-active" type="button" data-filter="all"
            aria-pressed="true">All <span id="conversation-count">0</span></button>
          <button class="filter-chip" type="button" disabled
            title="Unread counts are not provided by the current API">Unread</button>
          <button class="filter-chip" type="button" disabled
            title="Favorites are not provided by the current API">Favourites</button>
          <button class="filter-chip" type="button" data-filter="groups"
            aria-pressed="false">Groups</button>
          <button class="filter-chip add-filter" type="button" id="add-filter-button"
            aria-label="Start a new chat" title="Start a new chat">${icon("plus")}</button>
        </div>
        <div class="conversation-list" id="conversation-list">
          <div class="list-loading">Loading your conversations…</div>
        </div>
        <div class="sidebar-footer">
          <span class="connection-dot" id="connection-dot"></span>
          <span id="connection-label">Connecting to live chat</span>
        </div>
      </aside>

      <main class="chat-main">
        <section class="welcome-state" id="welcome-state">
          <div class="welcome-art" aria-hidden="true">
            <span class="art-orbit orbit-one"></span>
            <span class="art-orbit orbit-two"></span>
            <span class="art-bubble bubble-one">Hey there!</span>
            <span class="art-bubble bubble-two">${icon("sparkles")}</span>
            <span class="art-avatar">G</span>
          </div>
          <p class="eyebrow">YOUR SPACE, YOUR PEOPLE</p>
          <h1>Good conversations<br>start here.</h1>
          <p>Choose a conversation or find someone new to say hello to.</p>
          <button class="button button-primary" id="welcome-new-chat">Start a conversation</button>
        </section>

        <section class="conversation-view" id="conversation-view" hidden>
          <header class="chat-header">
            <button class="icon-button back-button" id="back-button"
              aria-label="Back to conversations">${icon("arrowLeft")}</button>
            <span class="avatar chat-avatar" id="chat-avatar">G</span>
            <div class="chat-title">
              <h2 id="chat-name">Conversation</h2>
              <p id="chat-status"> </p>
            </div>
            <div class="header-actions">
              <button class="icon-button" type="button" title="Video call"
                aria-label="Video call">${icon("video")}</button>
              <button class="icon-button" type="button" title="Search conversation"
                aria-label="Search conversation">${icon("search")}</button>
              <button class="icon-button" id="group-info-button"
                title="Conversation details" aria-label="Conversation details">${icon("more")}</button>
              <span class="icon-button more-menu-placeholder" id="more-menu-placeholder"
                aria-hidden="true">${icon("more")}</span>
            </div>
          </header>
          <div class="message-scroll" id="message-scroll">
            <div class="history-progress" id="history-progress" hidden>
              Loading conversation history…
            </div>
            <div class="messages" id="messages"></div>
          </div>
          <div class="typing-indicator" id="typing-indicator" hidden>
            <span class="typing-dots"><i></i><i></i><i></i></span>
            <span id="typing-label">Someone is typing</span>
          </div>
          <div class="reply-preview" id="reply-preview" hidden></div>
          <form class="composer" id="message-form">
            <input id="file-input" type="file"
              accept=".jpg,.jpeg,.png,.pdf,.txt,.docx" hidden>
            <button class="icon-button attach-button" id="attach-button"
              type="button" title="Attach a file" aria-label="Attach a file">${icon("paperclip")}</button>
            <button class="icon-button emoji-button" id="emoji-button" type="button"
              title="Insert emoji" aria-label="Insert emoji">${icon("smile")}</button>
            <textarea id="message-input" rows="1" maxlength="5000"
              placeholder="Type a message" aria-label="Message"></textarea>
            <button class="send-button" id="send-button" type="submit"
              aria-label="Send message" title="Send message">${icon("send")}</button>
          </form>
          <p class="composer-hint">Enter to send <span>·</span> Shift + Enter for a new line</p>
        </section>
      </main>
    </div>

    <dialog class="app-dialog" id="group-dialog"></dialog>
    <dialog class="app-dialog details-dialog" id="details-dialog"></dialog>
    <dialog class="app-dialog edit-dialog" id="edit-dialog"></dialog>
    <dialog class="app-dialog account-dialog" id="account-dialog"></dialog>`;

  const shell = root.querySelector("#app-shell");
  const conversationList = root.querySelector("#conversation-list");
  const peopleResults = root.querySelector("#people-results");
  const peopleSearch = root.querySelector("#people-search");
  const welcome = root.querySelector("#welcome-state");
  const conversationView = root.querySelector("#conversation-view");
  const messageScroll = root.querySelector("#message-scroll");
  const messagesElement = root.querySelector("#messages");
  const messageInput = root.querySelector("#message-input");
  const messageForm = root.querySelector("#message-form");
  const fileInput = root.querySelector("#file-input");
  const groupDialog = root.querySelector("#group-dialog");
  const detailsDialog = root.querySelector("#details-dialog");
  const editDialog = root.querySelector("#edit-dialog");
  const accountDialog = root.querySelector("#account-dialog");

  function titleFor(conversation) {
    if (conversation.conversation_type === "group") {
      return conversation.name || "Group conversation";
    }
    return conversation.members.find((member) => member.user_id !== currentUser.id)
      ?.username || "Direct conversation";
  }

  function otherMembers(conversation) {
    return conversation.members.filter((member) => member.user_id !== currentUser.id);
  }

  function conversationAvatar(conversation) {
    return initials(titleFor(conversation));
  }

  function renderConversationList() {
    root.querySelector("#conversation-count").textContent = String(conversations.length);
    const visibleConversations = activeFilter === "groups"
      ? conversations.filter((conversation) => conversation.conversation_type === "group")
      : conversations;
    if (!visibleConversations.length) {
      conversationList.innerHTML = `
        <div class="empty-list">
          <span class="empty-icon">${icon("sparkles")}</span>
          <strong>${activeFilter === "groups" ? "No groups yet" : "No conversations yet"}</strong>
          <p>Find a person or create a group to get started.</p>
        </div>`;
      return;
    }
    conversationList.innerHTML = visibleConversations.map((conversation) => {
      const title = titleFor(conversation);
      const selected = selectedConversation?.id === conversation.id;
      const directMember = conversation.conversation_type === "direct"
        ? otherMembers(conversation)[0]
        : null;
      const online = directMember ? presence.get(directMember.user_id) : null;
      const subtitle = conversation.conversation_type === "group"
        ? `${conversation.members.length} members`
        : (online === true ? "Online" : (online === false ? "Offline" : "Direct message"));
      const avatarPresence = online === true
        ? "avatar-online"
        : (online === false ? "avatar-offline" : "");
      return `
        <button class="conversation-item ${selected ? "is-selected" : ""}"
          type="button" data-conversation-id="${conversation.id}">
          <span class="avatar list-avatar ${avatarToneClass(title)}
            ${avatarPresence}">
            ${escapeHtml(conversationAvatar(conversation))}
          </span>
          <span class="conversation-copy">
            <strong>${escapeHtml(title)}</strong>
            <small>${escapeHtml(subtitle)}</small>
          </span>
          <span class="conversation-kind">
            ${conversation.conversation_type === "group" ? "GROUP" : ""}
          </span>
        </button>`;
    }).join("");
  }

  function setConnectionState(connected) {
    const dot = root.querySelector("#connection-dot");
    const label = root.querySelector("#connection-label");
    dot.classList.toggle("is-connected", connected);
    label.textContent = connected ? "Live connection" : "Reconnecting…";
    root.querySelector("#chat-status").classList.toggle("status-reconnecting", !connected);
    if (selectedConversation) {
      updateHeaderStatus();
    }
  }

  function updateHeaderStatus() {
    if (!selectedConversation) {
      return;
    }
    const status = root.querySelector("#chat-status");
    if (selectedConversation.conversation_type === "group") {
      status.classList.remove("is-online", "is-offline");
      status.textContent = `${selectedConversation.members.length} members · ${
        socket?.authenticated ? "Live" : "Reconnecting"
      }`;
      return;
    }
    const other = otherMembers(selectedConversation)[0];
    if (!other) {
      status.classList.remove("is-online", "is-offline");
      status.textContent = socket?.authenticated ? "Live connection" : "Reconnecting…";
      return;
    }
    const isOnline = presence.get(other.user_id);
    status.classList.toggle("is-online", isOnline === true);
    status.classList.toggle("is-offline", isOnline === false);
    status.textContent = isOnline === true
      ? "Online"
      : (isOnline === false ? "Offline" : "Status unavailable");
  }

  async function loadPresence() {
    const ids = [...new Set(conversations.flatMap(otherMembers).map((member) => member.user_id))];
    await Promise.all(ids.map(async (userId) => {
      try {
        const status = await api(`/users/${userId}/status`);
        presence.set(userId, status.is_online);
      } catch {
        presence.set(userId, null);
      }
    }));
    renderConversationList();
    updateHeaderStatus();
  }

  async function refreshConversations() {
    conversations = await api("/conversations");
    renderConversationList();
    await loadPresence();
  }

  function setActiveConversation(conversation) {
    selectedConversation = conversation;
    messages = [];
    receipts.clear();
    replyTarget = null;
    socketHasConnected = false;
    socket?.close();
    socket = null;
    for (const url of previewUrls.values()) {
      URL.revokeObjectURL(url);
    }
    previewUrls.clear();
    shell.classList.add("has-conversation");
    welcome.hidden = true;
    conversationView.hidden = false;
    root.querySelector("#chat-name").textContent = titleFor(conversation);
    root.querySelector("#chat-avatar").textContent = conversationAvatar(conversation);
    root.querySelector("#chat-avatar").classList.remove(
      "avatar-tone-0", "avatar-tone-1", "avatar-tone-2",
      "avatar-tone-3", "avatar-tone-4", "avatar-tone-5",
    );
    root.querySelector("#chat-avatar").classList.add(
      avatarToneClass(titleFor(conversation)),
    );
    root.querySelector("#chat-avatar").classList.toggle(
      "avatar-group",
      conversation.conversation_type === "group",
    );
    root.querySelector("#group-info-button").hidden =
      conversation.conversation_type !== "group";
    root.querySelector("#more-menu-placeholder").hidden =
      conversation.conversation_type === "group";
    updateHeaderStatus();
    renderConversationList();
    renderMessages(false);
    replyTarget = null;
    renderReplyPreview();

    const conversationId = conversation.id;
    socket = new ConversationSocket(conversationId, {
      onConnected: () => {
        if (selectedConversation?.id !== conversationId) {
          return;
        }
        setConnectionState(true);
        if (socketHasConnected) {
          loadHistory(conversationId, false);
        }
        socketHasConnected = true;
        acknowledgeVisibleMessages();
      },
      onDisconnected: () => {
        if (selectedConversation?.id === conversationId) {
          setConnectionState(false);
        }
      },
      onError: (message) => showToast(message, "error"),
      onEvent: (event) => {
        if (selectedConversation?.id === conversationId) {
          handleSocketEvent(event);
        }
      },
    });
    socket.connect();
    loadHistory(conversationId, true);
  }

  function upsertMessage(message) {
    if (!message || selectedConversation?.id !== message.conversation_id) {
      return;
    }
    const index = messages.findIndex((item) => item.id === message.id);
    if (index >= 0) {
      messages[index] = message;
    } else {
      messages.push(message);
      messages.sort((left, right) =>
        new Date(left.created_at) - new Date(right.created_at) || left.id - right.id);
    }
    renderMessages(true);
  }

  async function loadHistory(conversationId, initial) {
    if (loadingHistory || selectedConversation?.id !== conversationId) {
      return;
    }
    loadingHistory = true;
    const progress = root.querySelector("#history-progress");
    progress.hidden = false;
    let offset = 0;
    const loaded = [];
    try {
      while (selectedConversation?.id === conversationId) {
        const page = await api(
          `/conversations/${conversationId}/messages?limit=${HISTORY_PAGE_SIZE}&offset=${offset}`,
        );
        loaded.push(...page);
        if (page.length < HISTORY_PAGE_SIZE) {
          break;
        }
        offset += HISTORY_PAGE_SIZE;
      }
      if (selectedConversation?.id === conversationId) {
        const currentEvents = messages;
        messages = [];
        for (const message of [...loaded, ...currentEvents]) {
          const index = messages.findIndex((item) => item.id === message.id);
          if (index < 0) {
            messages.push(message);
          } else {
            messages[index] = message;
          }
        }
        messages.sort((left, right) =>
          new Date(left.created_at) - new Date(right.created_at) || left.id - right.id);
        renderMessages(initial);
        acknowledgeVisibleMessages();
        loadRecentReceipts();
      }
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      loadingHistory = false;
      progress.hidden = true;
    }
  }

  function receiptState(messageId) {
    return receipts.get(messageId) || { delivered: new Set(), read: new Set() };
  }

  async function loadRecentReceipts() {
    const ownMessages = messages
      .filter((message) => message.sender_id === currentUser.id)
      .slice(-20);
    if (!ownMessages.length || !selectedConversation) {
      return;
    }
    const conversationId = selectedConversation.id;
    await Promise.all(ownMessages.map(async (message) => {
      try {
        const status = await api(
          `/conversations/${conversationId}/messages/${message.id}/receipts`,
        );
        const state = { delivered: new Set(), read: new Set() };
        for (const recipient of status.recipients) {
          if (recipient.delivered_at) {
            state.delivered.add(recipient.user_id);
          }
          if (recipient.read_at) {
            state.read.add(recipient.user_id);
          }
        }
        receipts.set(message.id, state);
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) {
          showToast(error.message, "error");
        }
      }
    }));
    if (selectedConversation?.id === conversationId) {
      renderMessages(false);
    }
  }

  function acknowledgeVisibleMessages() {
    if (!selectedConversation || !socket?.authenticated) {
      return;
    }
    for (const message of messages) {
      if (message.sender_id !== currentUser.id && !message.is_deleted) {
        socket.send({ type: "message.delivered", message_id: message.id });
        socket.send({ type: "message.read", message_id: message.id });
      }
    }
  }

  function handleSocketEvent(event) {
    switch (event.type) {
      case "connected":
        break;
      case "message.created":
        if (event.message) {
          upsertMessage(event.message);
          if (event.message.sender_id !== currentUser.id) {
            socket?.send({
              type: "message.read",
              message_id: event.message.id,
            });
          }
        }
        break;
      case "message.updated": {
        const updated = event.message;
        if (updated) {
          upsertMessage(updated);
        }
        break;
      }
      case "message.deleted": {
        const deleted = messages.find((message) => message.id === event.message_id);
        if (deleted) {
          deleted.content = "This message was deleted";
          deleted.is_deleted = true;
          renderMessages(false);
        }
        break;
      }
      case "message.reactions.updated": {
        const target = messages.find((message) => message.id === event.message_id);
        if (target && Array.isArray(event.reactions)) {
          if (event.sender_id === currentUser.id) {
            target.reactions = event.reactions;
          } else {
            const mineByEmoji = new Map(
              (target.reactions || []).map((item) => [item.emoji, Boolean(item.reacted_by_me)]),
            );
            target.reactions = event.reactions.map((item) => ({
              ...item,
              reacted_by_me: Boolean(mineByEmoji.get(item.emoji)),
            }));
          }
          renderMessages(false);
        }
        break;
      }
      case "message.delivered":
      case "message.read": {
        const state = receiptState(event.message_id);
        state[event.type === "message.read" ? "read" : "delivered"].add(event.user_id);
        receipts.set(event.message_id, state);
        renderMessages(false);
        break;
      }
      case "presence.changed":
        presence.set(event.user_id, event.is_online);
        renderConversationList();
        updateHeaderStatus();
        break;
      case "typing.started":
        root.querySelector("#typing-label").textContent =
          `${event.username || "Someone"} is typing`;
        root.querySelector("#typing-indicator").hidden = false;
        break;
      case "typing.stopped":
        root.querySelector("#typing-indicator").hidden = true;
        break;
      case "error":
        showToast(event.detail || "A real-time action failed.", "error");
        break;
      default:
        break;
    }
  }

  function messageReceiptMarkup(message) {
    if (message.sender_id !== currentUser.id) {
      return "";
    }
    const state = receiptState(message.id);
    const recipients = otherMembers(selectedConversation || {}).length;
    const read = recipients > 0 && state.read.size >= recipients;
    const delivered = state.delivered.size > 0;
    const label = read ? "Read by everyone" : (delivered ? "Delivered" : "Sent");
    return `<span class="receipt-mark ${read ? "is-read" : ""}" title="${label}">
      ${read || delivered ? "✓✓" : "✓"}
    </span>`;
  }

  function attachmentMarkup(attachment) {
    const image = /\.(jpe?g|png)$/i.test(attachment.file_name || "");
    const preview = previewUrls.get(attachment.id);
    const fileName = escapeHtml(attachment.file_name);
    const path = escapeHtml(attachment.download_url);
    return `
      <div class="attachment-card">
        ${image && preview
          ? `<img class="attachment-preview" src="${escapeHtml(preview)}" alt="${fileName}">`
          : `<span class="attachment-icon">${icon(image ? "image" : "file")}</span>`}
        <span class="attachment-copy">
          <strong>${fileName}</strong>
          <small>${escapeHtml(formatFileSize(attachment.file_size))}</small>
        </span>
        <button class="icon-button attachment-download" type="button"
          data-action="download" data-path="${path}"
          data-file-name="${fileName}" aria-label="Download ${fileName}">
          ${icon("download")}</button>
      </div>`;
  }

  function messageMarkup(message) {
    const own = message.sender_id === currentUser.id;
    const content = escapeHtml(message.content).replace(/\n/g, "<br>");
    const reply = message.reply_to_message;
    const replyMarkup = reply
      ? `<div class="reply-quote">
          <strong>${escapeHtml(reply.sender_username)}</strong>
          <span>${escapeHtml(reply.content)}</span>
        </div>`
      : "";
    const reactions = (message.reactions || []).map((reaction) => `
      <button type="button"
        class="reaction-chip ${reaction.reacted_by_me ? "is-mine" : ""}"
        data-action="reaction" data-message-id="${message.id}"
        data-emoji="${escapeHtml(reaction.emoji)}"
        aria-label="${reaction.count} ${escapeHtml(reaction.emoji)} reactions">
        ${escapeHtml(reaction.emoji)} <span>${reaction.count}</span>
      </button>`).join("");
    const quickReactions = SUPPORTED_REACTIONS.map((emoji) => `
      <button type="button" class="quick-reaction" data-action="set-reaction"
        data-message-id="${message.id}" data-emoji="${escapeHtml(emoji)}"
        aria-label="React with ${escapeHtml(emoji)}" title="React with ${escapeHtml(emoji)}">
        ${escapeHtml(emoji)}
      </button>`).join("");
    const canModify = own && !message.is_deleted;
    const editButton = canModify
      ? `<button type="button" class="message-action-text" data-action="edit"
          data-message-id="${message.id}" title="Edit message">Edit</button>`
      : "";
    const deleteButton = canModify
      ? `<button type="button" class="message-action-text" data-action="delete"
          data-message-id="${message.id}" title="Delete message">Delete</button>`
      : "";
    const messageAttachments = (message.attachments || []).map(attachmentMarkup).join("");
    const state = receiptState(message.id);
    return `
      <article class="message-row ${own ? "is-own" : ""}" data-message-id="${message.id}">
        ${own ? "" : `<span class="avatar message-avatar ${avatarToneClass(message.sender_username)}">${escapeHtml(initials(message.sender_username))}</span>`}
        <div class="message-body">
          ${own ? "" : `<span class="message-sender">${escapeHtml(message.sender_username)}</span>`}
          <div class="message-bubble">
            ${replyMarkup}
            ${messageAttachments}
            <div class="message-content ${message.is_deleted ? "deleted-content" : ""}">${content}</div>
          </div>
          <div class="message-meta">
            <time>${escapeHtml(formatTime(message.created_at))}</time>
            ${message.is_edited ? '<span>Edited</span>' : ""}
            ${messageReceiptMarkup(message)}
            <div class="message-actions" role="toolbar" aria-label="Message actions">
              <div class="quick-reactions" role="group" aria-label="Quick reactions">
                ${quickReactions}
              </div>
              <span class="message-action-divider" aria-hidden="true"></span>
              <button type="button" data-action="reply" data-message-id="${message.id}"
                class="message-action-icon" aria-label="Reply to message"
                title="Reply">${icon("reply")}</button>
              <button type="button" data-action="copy" data-message-id="${message.id}"
                class="message-action-icon" aria-label="Copy message"
                title="Copy message">${icon("copy")}</button>
              <button type="button" data-action="toggle-reactions"
                data-message-id="${message.id}" class="message-action-icon"
                aria-label="More reactions" title="More reactions">${icon("smilePlus")}</button>
              ${editButton}${deleteButton}
            </div>
          </div>
          <div class="reaction-row">${reactions}
            <div class="reaction-picker" data-picker="${message.id}" hidden>
              ${SUPPORTED_REACTIONS.map((emoji) =>
                `<button type="button" data-action="set-reaction"
                  data-message-id="${message.id}" data-emoji="${emoji}">${emoji}</button>`,
              ).join("")}
            </div>
          </div>
        </div>
      </article>`;
  }

  function loadImagePreviews() {
    for (const message of messages) {
      for (const attachment of message.attachments || []) {
        if (!/\.(jpe?g|png)$/i.test(attachment.file_name || "") ||
            previewUrls.has(attachment.id)) {
          continue;
        }
        const url = attachment.download_url;
        api(url, { responseType: "blob" }).then(({ blob }) => {
          if (selectedConversation?.id !== message.conversation_id) {
            return;
          }
          const objectUrl = URL.createObjectURL(blob);
          previewUrls.set(attachment.id, objectUrl);
          const image = messagesElement.querySelector(
            `[data-message-id="${message.id}"] .attachment-card`,
          );
          if (image && image.isConnected) {
            image.insertAdjacentHTML(
              "afterbegin",
              `<img class="attachment-preview" src="${escapeHtml(objectUrl)}"
                alt="${escapeHtml(attachment.file_name)}">`,
            );
            image.querySelector(".attachment-icon")?.remove();
          }
        }).catch((error) => showToast(error.message, "error"));
      }
    }
  }

  function renderMessages(scrollToBottom) {
    const wasAtBottom =
      messageScroll.scrollHeight - messageScroll.scrollTop - messageScroll.clientHeight < 120;
    for (const url of previewUrls.values()) {
      URL.revokeObjectURL(url);
    }
    previewUrls.clear();
    messagesElement.innerHTML = messages.map(messageMarkup).join("");
    if (scrollToBottom || wasAtBottom) {
      messageScroll.scrollTop = messageScroll.scrollHeight;
    }
    loadImagePreviews();
  }

  function renderReplyPreview() {
    const preview = root.querySelector("#reply-preview");
    if (!replyTarget) {
      preview.hidden = true;
      preview.innerHTML = "";
      return;
    }
    preview.hidden = false;
    preview.innerHTML = `
      <div class="reply-preview-copy">
        <strong>Replying to ${escapeHtml(replyTarget.sender_username)}</strong>
        <span>${escapeHtml(replyTarget.content)}</span>
      </div>
      <button type="button" class="icon-button" id="cancel-reply"
        aria-label="Cancel reply">${icon("close")}</button>`;
    preview.querySelector("#cancel-reply").addEventListener("click", () => {
      replyTarget = null;
      renderReplyPreview();
    });
  }

  async function sendMessage(event) {
    event.preventDefault();
    const content = messageInput.value;
    if (!selectedConversation || !content.trim()) {
      return;
    }
    const payload = {
      content,
      reply_to_message_id: replyTarget?.id ?? null,
    };
    const conversationId = selectedConversation.id;
    messageInput.value = "";
    messageInput.style.height = "";
    replyTarget = null;
    renderReplyPreview();
    if (socket?.send(payload)) {
      stopTyping();
      return;
    }
    try {
      const saved = await api(`/conversations/${conversationId}/messages`, {
        method: "POST",
        body: payload,
      });
      upsertMessage(saved);
      showToast("Message sent. Live updates will resume when reconnected.");
    } catch (error) {
      messageInput.value = content;
      showToast(error.message, "error");
    }
    stopTyping();
  }

  function stopTyping() {
    window.clearTimeout(typingTimer);
    if (isTyping) {
      socket?.send({ type: "typing.stop" });
      isTyping = false;
    }
  }

  function startTyping() {
    if (!selectedConversation) {
      return;
    }
    if (!isTyping) {
      isTyping = socket?.send({ type: "typing.start" }) || false;
    }
    window.clearTimeout(typingTimer);
    typingTimer = window.setTimeout(stopTyping, 1800);
  }

  async function uploadFile(file) {
    if (!selectedConversation || !file) {
      return;
    }
    const formData = new FormData();
    formData.append("file", file);
    formData.append("caption", messageInput.value);
    const conversationId = selectedConversation.id;
    root.querySelector("#send-button").disabled = true;
    try {
      const message = await api(
        `/conversations/${conversationId}/messages/attachments`,
        { method: "POST", body: formData },
      );
      upsertMessage(message);
      messageInput.value = "";
      showToast("File shared.");
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      root.querySelector("#send-button").disabled = false;
      fileInput.value = "";
    }
  }

  async function runMessageAction(button) {
    const messageId = Number(button.dataset.messageId);
    const message = messages.find((item) => item.id === messageId);
    if (!message) {
      return;
    }
    switch (button.dataset.action) {
      case "reply":
        if (!message.is_deleted) {
          replyTarget = message;
          renderReplyPreview();
          messageInput.focus();
        }
        break;
      case "edit":
        openEditDialog(message);
        break;
      case "delete":
        await deleteMessage(message);
        break;
      case "toggle-reactions": {
        const picker = messagesElement.querySelector(`[data-picker="${messageId}"]`);
        if (picker) {
          picker.hidden = !picker.hidden;
        }
        break;
      }
      case "reaction":
        await changeReaction(message, button.dataset.emoji, button.classList.contains("is-mine"));
        break;
      case "set-reaction":
        await changeReaction(message, button.dataset.emoji, false);
        break;
      case "copy":
        await copyMessage(message);
        break;
      case "download":
        await downloadAttachment(button.dataset.path, button.dataset.fileName);
        break;
      default:
        break;
    }
  }

  async function changeReaction(message, emoji, remove) {
    const conversationId = selectedConversation.id;
    try {
      const result = await api(
        `/conversations/${conversationId}/messages/${message.id}/reactions`,
        remove
          ? { method: "DELETE" }
          : { method: "PUT", body: { emoji } },
      );
      message.reactions = result.reactions;
      renderMessages(false);
    } catch (error) {
      showToast(error.message, "error");
    }
  }

  async function deleteMessage(message) {
    try {
      const deleted = await api(
        `/conversations/${selectedConversation.id}/messages/${message.id}`,
        { method: "DELETE" },
      );
      upsertMessage(deleted);
      showToast("Message deleted.");
    } catch (error) {
      showToast(error.message, "error");
    }
  }

  async function copyMessage(message) {
    if (!navigator.clipboard?.writeText) {
      showToast("Clipboard access is unavailable in this browser.", "error");
      return;
    }
    try {
      await navigator.clipboard.writeText(message.content);
      showToast("Message copied.");
    } catch {
      showToast("Unable to copy the message. Check browser clipboard permissions.", "error");
    }
  }

  function openEditDialog(message) {
    editDialog.innerHTML = `
      <form class="dialog-form" id="edit-form">
        <div class="dialog-heading">
          <div><p class="eyebrow">MESSAGE</p><h2>Edit message</h2></div>
          <button class="icon-button" type="button" data-close-dialog
            aria-label="Close dialog">${icon("close")}</button>
        </div>
        <label for="edit-content">Updated message</label>
        <textarea id="edit-content" maxlength="5000" required>${escapeHtml(message.content)}</textarea>
        <p class="form-error" id="edit-error" role="alert"></p>
        <div class="dialog-actions">
          <button class="button button-soft" type="button" data-close-dialog>Cancel</button>
          <button class="button button-primary" type="submit">Save changes</button>
        </div>
      </form>`;
    editDialog.showModal();
    editDialog.querySelectorAll("[data-close-dialog]").forEach((button) => {
      button.addEventListener("click", () => editDialog.close());
    });
    editDialog.querySelector("#edit-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const error = editDialog.querySelector("#edit-error");
      const content = editDialog.querySelector("#edit-content").value;
      try {
        const updated = await api(
          `/conversations/${selectedConversation.id}/messages/${message.id}`,
          { method: "PATCH", body: { content } },
        );
        upsertMessage(updated);
        editDialog.close();
      } catch (requestError) {
        error.textContent = requestError.message;
      }
    });
  }

  async function downloadAttachment(path, fileName) {
    try {
      const { blob } = await api(path, { responseType: "blob" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = fileName || "download";
      document.body.append(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      showToast(error.message, "error");
    }
  }

  async function searchPeople(query, resultsElement, onSelect, selectedIds = new Set()) {
    const value = query.trim();
    if (!value) {
      resultsElement.innerHTML = "";
      return;
    }
    try {
      const users = await api(`/users/search?q=${encodeURIComponent(value)}`);
      const eligible = users.filter((user) => user.id !== currentUser.id);
      resultsElement.innerHTML = eligible.length
        ? eligible.map((user) => `
          <button type="button" class="user-result" data-user-id="${user.id}">
            <span class="avatar user-result-avatar ${avatarToneClass(user.username)}">
              ${escapeHtml(initials(user.username))}
            </span>
            <span><strong>${escapeHtml(user.username)}</strong>
              <small>${escapeHtml(user.email)}</small></span>
            <span class="user-result-action">${selectedIds.has(user.id)
              ? icon("check")
              : icon("plus")}</span>
          </button>`).join("")
        : '<p class="results-empty">No people found.</p>';
      resultsElement.querySelectorAll("[data-user-id]").forEach((button) => {
        button.addEventListener("click", () => {
          const user = eligible.find((item) => item.id === Number(button.dataset.userId));
          if (user) {
            onSelect(user);
          }
        });
      });
    } catch (error) {
      resultsElement.innerHTML =
        `<p class="results-error">${escapeHtml(error.message)}</p>`;
    }
  }

  async function openDirectConversation(user) {
    try {
      const result = await api("/conversations", {
        method: "POST",
        body: { user_id: user.id },
      });
      await refreshConversations();
      const conversation = conversations.find((item) => item.id === result.id);
      if (conversation) {
        setActiveConversation(conversation);
      }
      peopleSearch.value = "";
      peopleResults.hidden = true;
    } catch (error) {
      showToast(error.message, "error");
    }
  }

  function openGroupDialog() {
    const selected = new Map();
    groupDialog.innerHTML = `
      <form class="dialog-form" id="group-form">
        <div class="dialog-heading">
          <div><p class="eyebrow">BRING PEOPLE TOGETHER</p><h2>Create a group</h2></div>
          <button class="icon-button" type="button" data-close-dialog
            aria-label="Close dialog">${icon("close")}</button>
        </div>
        <label for="group-name">Group name</label>
        <input id="group-name" name="name" maxlength="100" required
          placeholder="e.g. Weekend plans">
        <label for="group-search">Add members</label>
        <input id="group-search" type="search" autocomplete="off"
          placeholder="Search by username or email">
        <div class="selected-members" id="selected-members"></div>
        <div class="dialog-results" id="group-results"></div>
        <p class="form-error" id="group-error" role="alert"></p>
        <div class="dialog-actions">
          <button class="button button-soft" type="button" data-close-dialog>Cancel</button>
          <button class="button button-primary" type="submit">Create group</button>
        </div>
      </form>`;
    groupDialog.showModal();
    groupDialog.querySelectorAll("[data-close-dialog]").forEach((button) => {
      button.addEventListener("click", () => groupDialog.close());
    });
    const searchInput = groupDialog.querySelector("#group-search");
    const results = groupDialog.querySelector("#group-results");
    const renderSelected = () => {
      groupDialog.querySelector("#selected-members").innerHTML =
        [...selected.values()].map((user) => `
          <button type="button" class="member-chip" data-remove-user="${user.id}">
            ${escapeHtml(user.username)} <span>${icon("close")}</span>
          </button>`).join("");
      groupDialog.querySelectorAll("[data-remove-user]").forEach((button) => {
        button.addEventListener("click", () => {
          selected.delete(Number(button.dataset.removeUser));
          renderSelected();
        });
      });
    };
    searchInput.addEventListener("input", () => {
      window.clearTimeout(groupSearchTimer);
      groupSearchTimer = window.setTimeout(() => {
        searchPeople(searchInput.value, results, (user) => {
          selected.set(user.id, user);
          renderSelected();
          searchPeople(searchInput.value, results, chooseMember, new Set(selected.keys()));
        }, new Set(selected.keys()));
      }, 250);
    });
    const chooseMember = (user) => {
      if (selected.has(user.id)) {
        selected.delete(user.id);
      } else {
        selected.set(user.id, user);
      }
      renderSelected();
      searchPeople(searchInput.value, results, chooseMember, new Set(selected.keys()));
    };
    groupDialog.querySelector("#group-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const error = groupDialog.querySelector("#group-error");
      const name = groupDialog.querySelector("#group-name").value.trim();
      if (!selected.size) {
        error.textContent = "Choose at least one other member.";
        return;
      }
      try {
        const created = await api("/conversations/groups", {
          method: "POST",
          body: { name, member_ids: [...selected.keys()] },
        });
        groupDialog.close();
        await refreshConversations();
        const conversation = conversations.find((item) => item.id === created.id);
        if (conversation) {
          setActiveConversation(conversation);
        }
        showToast("Group created.");
      } catch (requestError) {
        error.textContent = requestError.message;
      }
    });
  }

  async function openGroupDetails() {
    if (!selectedConversation || selectedConversation.conversation_type !== "group") {
      return;
    }
    const conversationId = selectedConversation.id;
    detailsDialog.innerHTML = '<div class="details-loading">Loading group details…</div>';
    detailsDialog.showModal();
    try {
      const details = await api(`/conversations/${conversationId}`);
      if (!detailsDialog.open || selectedConversation?.id !== conversationId) {
        return;
      }
      const isOwner = details.members.some(
        (member) => member.user_id === currentUser.id && member.role === "owner",
      );
      detailsDialog.innerHTML = `
        <div class="dialog-form">
          <div class="dialog-heading">
            <div><p class="eyebrow">GROUP CONVERSATION</p>
              <h2>${escapeHtml(details.name)}</h2></div>
            <button class="icon-button" type="button" data-close-dialog
              aria-label="Close dialog">${icon("close")}</button>
          </div>
          <p class="details-subtitle">${details.members.length} members</p>
          <div class="group-member-list">
            ${details.members.map((member) => `
              <div class="group-member">
                <span class="avatar ${avatarToneClass(member.username)}">
                  ${escapeHtml(initials(member.username))}
                </span>
                <span><strong>${escapeHtml(member.username)}</strong>
                  <small>${member.role === "owner" ? "Group creator" : "Member"}</small></span>
                ${isOwner && member.user_id !== currentUser.id
                  ? `<button type="button" class="text-button remove-member"
                      data-remove-member="${member.user_id}">Remove</button>`
                  : ""}
              </div>`).join("")}
          </div>
          ${isOwner ? `
            <label for="add-member-search">Add a member</label>
            <input id="add-member-search" type="search" autocomplete="off"
              placeholder="Search by username or email">
            <div class="dialog-results" id="add-member-results"></div>` : ""}
        </div>`;
      detailsDialog.querySelector("[data-close-dialog]").addEventListener(
        "click",
        () => detailsDialog.close(),
      );
      detailsDialog.querySelectorAll("[data-remove-member]").forEach((button) => {
        button.addEventListener("click", async () => {
          try {
            await api(
              `/conversations/${conversationId}/members/${button.dataset.removeMember}`,
              { method: "DELETE" },
            );
            await refreshConversations();
            selectedConversation = conversations.find((item) => item.id === conversationId);
            detailsDialog.close();
            if (selectedConversation) {
              openGroupDetails();
            }
            showToast("Member removed.");
          } catch (error) {
            showToast(error.message, "error");
          }
        });
      });
      const addSearch = detailsDialog.querySelector("#add-member-search");
      if (addSearch) {
        const addResults = detailsDialog.querySelector("#add-member-results");
        addSearch.addEventListener("input", () => {
          window.clearTimeout(groupSearchTimer);
          groupSearchTimer = window.setTimeout(() => {
            searchPeople(addSearch.value, addResults, async (user) => {
              try {
                await api(`/conversations/${conversationId}/members`, {
                  method: "POST",
                  body: { user_id: user.id },
                });
                await refreshConversations();
                selectedConversation = conversations.find(
                  (item) => item.id === conversationId,
                );
                detailsDialog.close();
                if (selectedConversation) {
                  openGroupDetails();
                }
                showToast("Member added.");
              } catch (error) {
                showToast(error.message, "error");
              }
            });
          }, 250);
        });
      }
    } catch (error) {
      detailsDialog.innerHTML = `
        <div class="dialog-form">
          <p class="form-error">${escapeHtml(error.message)}</p>
          <button class="button button-soft" type="button"
            data-close-dialog>Close</button>
        </div>`;
      detailsDialog.querySelector("[data-close-dialog]").addEventListener(
        "click",
        () => detailsDialog.close(),
      );
    }
  }

  function openAccountMenu() {
    accountDialog.innerHTML = `
      <div class="dialog-form">
        <div class="dialog-heading">
          <div><p class="eyebrow">ACCOUNT</p><h2>Account settings</h2></div>
          <button class="icon-button" type="button" data-close-account
            aria-label="Close account settings">${icon("close")}</button>
        </div>
        <div class="account-identity">
          <span class="avatar avatar-self ${selfAvatarTone}">
            ${escapeHtml(initials(currentUser.username))}
          </span>
          <span><strong>${escapeHtml(currentUser.username)}</strong>
            <small>${escapeHtml(currentUser.email)}</small></span>
        </div>
        <form id="account-profile-form" class="dialog-form">
          <label for="account-first-name">First name</label>
          <input id="account-first-name" name="first_name" maxlength="100"
            value="${escapeHtml(currentUser.first_name || "")}">
          <label for="account-last-name">Last name</label>
          <input id="account-last-name" name="last_name" maxlength="100"
            value="${escapeHtml(currentUser.last_name || "")}">
          <label for="account-username">Username</label>
          <input id="account-username" name="username" minlength="3" maxlength="20"
            value="${escapeHtml(currentUser.username)}">
          <label for="account-email">Email address</label>
          <input id="account-email" name="email" type="email" maxlength="254"
            value="${escapeHtml(currentUser.email)}">
          <p class="form-error" id="account-profile-error" role="alert"></p>
          <button class="button button-soft" type="submit">Save profile</button>
        </form>
        <form id="change-password-form" class="dialog-form">
          <label for="account-current-password">Current password</label>
          <input id="account-current-password" name="current_password" type="password"
            autocomplete="current-password" required>
          <label for="account-new-password">New password</label>
          <input id="account-new-password" name="new_password" type="password"
            autocomplete="new-password" minlength="8" maxlength="128" required>
          <label for="account-confirm-password">Confirm new password</label>
          <input id="account-confirm-password" name="confirm_password" type="password"
            autocomplete="new-password" minlength="8" maxlength="128" required>
          <p class="form-error" id="change-password-error" role="alert"></p>
          <button class="button button-soft" type="submit">Change password</button>
        </form>
        <button class="button button-soft account-action" id="sign-out-button"
          type="button">Sign out</button>
        <button class="button button-soft account-action" id="sign-out-all-button"
          type="button">Sign out all devices</button>
        <button class="button account-delete-link" id="begin-delete-account"
          type="button">Delete account</button>
      </div>`;
    accountDialog.showModal();
    accountDialog.querySelector("[data-close-account]").addEventListener(
      "click",
      () => accountDialog.close(),
    );
    accountDialog.querySelector("#account-profile-form").addEventListener(
      "submit",
      async (event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const error = accountDialog.querySelector("#account-profile-error");
        const formData = new FormData(form);
        error.textContent = "";
        try {
          const updated = await api("/users/me", {
            method: "PATCH",
            body: {
              first_name: formData.get("first_name"),
              last_name: formData.get("last_name"),
              username: formData.get("username"),
              email: formData.get("email"),
            },
          });
          currentUser = updated;
          showToast("Profile updated.");
        } catch (requestError) {
          error.textContent = requestError.message || "Profile update failed.";
        }
      },
    );
    accountDialog.querySelector("#change-password-form").addEventListener(
      "submit",
      async (event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const formData = new FormData(form);
        const error = accountDialog.querySelector("#change-password-error");
        error.textContent = "";
        if (formData.get("new_password") !== formData.get("confirm_password")) {
          error.textContent = "Passwords do not match.";
          return;
        }
        try {
          await api("/auth/change-password", {
            method: "POST",
            body: {
              current_password: formData.get("current_password"),
              new_password: formData.get("new_password"),
              confirm_password: formData.get("confirm_password"),
            },
          });
          socket?.close();
          accountDialog.close();
          onLogout();
        } catch (requestError) {
          error.textContent = requestError.message || "Password change failed.";
        }
      },
    );
    accountDialog.querySelector("#sign-out-button").addEventListener(
      "click",
      async () => {
        try {
          await api("/auth/logout", { method: "POST" });
        } catch {
          // Local logout still clears the token when the API is unavailable.
        }
        socket?.close();
        accountDialog.close();
        onLogout();
      },
    );
    accountDialog.querySelector("#sign-out-all-button").addEventListener(
      "click",
      async () => {
        try {
          await api("/auth/logout-all", { method: "POST" });
        } catch {
          // Local logout still clears the token when the API is unavailable.
        }
        socket?.close();
        accountDialog.close();
        onLogout();
      },
    );
    accountDialog.querySelector("#begin-delete-account").addEventListener(
      "click",
      showDeleteAccountConfirmation,
    );
  }

  function showDeleteAccountConfirmation() {
    accountDialog.innerHTML = `
      <form class="dialog-form delete-account-form" id="delete-account-form">
        <div class="dialog-heading">
          <div><p class="eyebrow">ACCOUNT ACTION</p><h2>Deactivate your account?</h2></div>
          <button class="icon-button" type="button" data-close-account
            aria-label="Close account settings">${icon("close")}</button>
        </div>
        <p class="delete-warning">
          Your account will be deactivated and you will be signed out. Existing
          conversations and message history will remain intact.
        </p>
        <label for="delete-account-password">Confirm your password</label>
        <input id="delete-account-password" name="password" type="password"
          autocomplete="current-password" required>
        <p class="form-error" id="delete-account-error" role="alert"></p>
        <label class="delete-confirmation">
          <input id="delete-account-confirm" type="checkbox" required>
          I understand this account will be deactivated.
        </label>
        <div class="dialog-actions">
          <button class="button button-soft" type="button" data-close-account>
            Cancel
          </button>
          <button class="button account-delete-button" type="submit">
            Deactivate account
          </button>
        </div>
      </form>`;
    accountDialog.querySelectorAll("[data-close-account]").forEach((button) => {
      button.addEventListener("click", () => accountDialog.close());
    });
    accountDialog.querySelector("#delete-account-form").addEventListener(
      "submit",
      async (event) => {
        event.preventDefault();
        const form = event.currentTarget;
        if (!form.reportValidity()) {
          return;
        }
        const error = accountDialog.querySelector("#delete-account-error");
        const button = form.querySelector('[type="submit"]');
        button.disabled = true;
        error.textContent = "";
        try {
          const result = await api("/auth/account", {
            method: "DELETE",
            body: {
              password: accountDialog.querySelector("#delete-account-password").value,
            },
          });
          socket?.close();
          accountDialog.close();
          onAccountDeleted(result.cleanup_warning || "");
        } catch (requestError) {
          error.textContent =
            requestError.message || "Account deletion failed. Please try again.";
        } finally {
          if (button.isConnected) {
            button.disabled = false;
          }
        }
      },
    );
  }

  function leaveConversation() {
    socket?.close();
    socket = null;
    selectedConversation = null;
    messages = [];
    replyTarget = null;
    shell.classList.remove("has-conversation");
    conversationView.hidden = true;
    welcome.hidden = false;
    renderConversationList();
  }

  root.querySelector("#account-menu-button").addEventListener("click", openAccountMenu);
  root.querySelector("#new-chat-button").addEventListener("click", () => {
    peopleSearch.focus();
  });
  root.querySelector("#add-filter-button").addEventListener("click", () => {
    peopleSearch.focus();
  });
  root.querySelector(".conversation-filters").addEventListener("click", (event) => {
    const button = event.target.closest("[data-filter]");
    if (!button) {
      return;
    }
    activeFilter = button.dataset.filter;
    root.querySelectorAll(".filter-chip[data-filter]").forEach((chip) => {
      const active = chip === button;
      chip.classList.toggle("is-active", active);
      chip.setAttribute("aria-pressed", String(active));
    });
    renderConversationList();
  });
  root.querySelector("#welcome-new-chat").addEventListener("click", () => {
    peopleSearch.focus();
  });
  root.querySelector("#new-group-button").addEventListener("click", openGroupDialog);
  root.querySelector("#back-button").addEventListener("click", leaveConversation);
  root.querySelector("#group-info-button").addEventListener("click", openGroupDetails);
  conversationList.addEventListener("click", (event) => {
    const button = event.target.closest("[data-conversation-id]");
    if (!button) {
      return;
    }
    const conversation = conversations.find(
      (item) => item.id === Number(button.dataset.conversationId),
    );
    if (conversation) {
      setActiveConversation(conversation);
    }
  });
  peopleSearch.addEventListener("input", () => {
    window.clearTimeout(contactSearchTimer);
    contactSearchTimer = window.setTimeout(async () => {
      const query = peopleSearch.value.trim();
      if (!query) {
        peopleResults.hidden = true;
        peopleResults.innerHTML = "";
        return;
      }
      peopleResults.hidden = false;
      await searchPeople(query, peopleResults, openDirectConversation);
    }, 250);
  });
  messageForm.addEventListener("submit", sendMessage);
  messageInput.addEventListener("input", () => {
    messageInput.style.height = "auto";
    messageInput.style.height = `${Math.min(messageInput.scrollHeight, 140)}px`;
    if (messageInput.value.trim()) {
      startTyping();
    } else {
      stopTyping();
    }
  });
  messageInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      messageForm.requestSubmit();
    }
  });
  messageInput.addEventListener("blur", stopTyping);
  root.querySelector("#attach-button").addEventListener("click", () => fileInput.click());
  root.querySelector("#emoji-button").addEventListener("click", () => {
    const start = messageInput.selectionStart;
    const end = messageInput.selectionEnd;
    messageInput.setRangeText("🙂", start, end, "end");
    messageInput.dispatchEvent(new Event("input", { bubbles: true }));
    messageInput.focus();
  });
  fileInput.addEventListener("change", () => uploadFile(fileInput.files?.[0]));
  function closeMessageTools() {
    messagesElement.querySelectorAll(".message-row.is-actions-open").forEach((row) => {
      row.classList.remove("is-actions-open");
    });
    messagesElement.querySelectorAll(".reaction-picker:not([hidden])").forEach((picker) => {
      picker.hidden = true;
    });
  }

  messagesElement.addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (button) {
      runMessageAction(button);
      return;
    }
    if (!window.matchMedia("(pointer: coarse)").matches) {
      return;
    }
    const row = event.target.closest(".message-row");
    const shouldOpen = row && !row.classList.contains("is-actions-open");
    closeMessageTools();
    if (shouldOpen) {
      row.classList.add("is-actions-open");
    }
  });
  messagesElement.addEventListener("pointerout", (event) => {
    if (window.matchMedia("(pointer: coarse)").matches) {
      return;
    }
    const row = event.target.closest(".message-row");
    const nextTarget = event.relatedTarget;
    if (row && (!(nextTarget instanceof Node) || !row.contains(nextTarget))) {
      const picker = row.querySelector(".reaction-picker");
      if (picker) {
        picker.hidden = true;
      }
    }
  });
  root.addEventListener("click", (event) => {
    if (window.matchMedia("(pointer: coarse)").matches &&
        !event.target.closest(".message-row")) {
      closeMessageTools();
    }
  });
  root.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      stopTyping();
    }
  });
  groupDialog.addEventListener("click", (event) => {
    if (event.target === groupDialog) {
      groupDialog.close();
    }
  });
  detailsDialog.addEventListener("click", (event) => {
    if (event.target === detailsDialog) {
      detailsDialog.close();
    }
  });
  editDialog.addEventListener("click", (event) => {
    if (event.target === editDialog) {
      editDialog.close();
    }
  });
  accountDialog.addEventListener("click", (event) => {
    if (event.target === accountDialog) {
      accountDialog.close();
    }
  });
  window.addEventListener("beforeunload", () => socket?.close());

  refreshConversations().catch((error) => {
    conversationList.innerHTML =
      `<div class="list-error">${escapeHtml(error.message)}</div>`;
  });

  return () => {
    window.clearTimeout(typingTimer);
    socket?.close();
    for (const url of previewUrls.values()) {
      URL.revokeObjectURL(url);
    }
  };
}
