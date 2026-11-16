// ==================== 打字机效果输出 ====================

// 带打字机效果的消息添加
async function addMessageWithTypingEffect(type, content, speed = 15, options = {}) {
    if (options.messageId && displayedMessageIds.has(options.messageId)) return;
    if (options.messageId) displayedMessageIds.add(options.messageId);
    const messageDiv = document.createElement('div');
    messageDiv.className = `message ${type}`;

    const contentDiv = document.createElement('div');
    contentDiv.className = 'message-content';

    const metaDiv = document.createElement('div');
    metaDiv.className = 'message-meta';
    metaDiv.textContent = typeof workflowDisplayTimeString === 'function'
        ? workflowDisplayTimeString()
        : new Date().toLocaleTimeString('zh-CN');

    messageDiv.appendChild(contentDiv);
    messageDiv.appendChild(metaDiv);
    chatContainer.appendChild(messageDiv);

    // 逐字显示内容
    let displayedContent = '';
    const displayText = type !== 'user' && !options.technicalDetailsRequested
        ? hideTechnicalDetails(normalizeAssistantMarkdown(content)) : content;
    const chars = displayText.split('');

    for (let i = 0; i < chars.length; i++) {
        displayedContent += chars[i];

        // 打字过程中只写纯文本，最终再一次性渲染 Markdown，避免 O(n²) 解析。
        contentDiv.textContent = displayedContent;

        chatContainer.scrollTop = chatContainer.scrollHeight;

        // 控制显示速度（跳过部分字符以加速长文本）
        if (chars.length > 200) {
            // 长文本：每5个字符暂停一次
            if (i % 5 === 0) {
                await new Promise(resolve => setTimeout(resolve, speed));
            }
        } else {
            // 短文本：每个字符都暂停
            await new Promise(resolve => setTimeout(resolve, speed));
        }
    }

    // 最终渲染完整且已净化的 Markdown。
    contentDiv.innerHTML = renderMarkdownSafe(content, {...options, formatProse: type !== 'user'});
    if (contentDiv.querySelector('table')) contentDiv.classList.add('has-data-table');
    chatContainer.scrollTop = chatContainer.scrollHeight;
}

// ==================== 真流式输出（LLM边生成边显示）====================
let streamingMessageDiv = null;  // 当前流式消息的DOM元素
let streamingContentDiv = null;  // 当前流式消息的内容区域
let streamingText = '';          // 累积的流式文本
let isStreaming = false;         // 是否正在流式输出
let streamOutputCompleted = false;  // 本次对话是否已通过流式输出完成（避免API响应重复显示）

// 开始流式消息
function startLLMStream() {
    isStreaming = true;
    streamOutputCompleted = false;
    streamingText = '';

    streamingMessageDiv = document.createElement('div');
    streamingMessageDiv.className = 'message assistant';
    streamingMessageDiv.id = 'llm-streaming-message';

    streamingContentDiv = document.createElement('div');
    streamingContentDiv.className = 'message-content';
    streamingContentDiv.innerHTML = ''; // 初始为空

    const metaDiv = document.createElement('div');
    metaDiv.className = 'message-meta';
    metaDiv.textContent = typeof workflowDisplayTimeString === 'function'
        ? workflowDisplayTimeString()
        : new Date().toLocaleTimeString('zh-CN');

    streamingMessageDiv.appendChild(streamingContentDiv);
    streamingMessageDiv.appendChild(metaDiv);
    chatContainer.appendChild(streamingMessageDiv);
    chatContainer.scrollTop = chatContainer.scrollHeight;

    console.log('[流式输出] 开始');
}

// 追加流式token
function appendLLMToken(token) {
    if (!isStreaming || !streamingContentDiv) return;

    streamingText += token;

    // 流式阶段使用纯文本，结束时再解析 Markdown，避免反复解析和 XSS。
    streamingContentDiv.textContent = streamingText;

    chatContainer.scrollTop = chatContainer.scrollHeight;
}

// 结束流式输出
function endLLMStream() {
    if (!isStreaming) return;

    // 最终渲染
    if (streamingContentDiv && streamingText) {
        streamingContentDiv.innerHTML = renderMarkdownSafe(streamingText);
    }

    // 清理ID
    if (streamingMessageDiv) {
        streamingMessageDiv.removeAttribute('id');
    }

    isStreaming = false;
    streamingMessageDiv = null;
    streamingContentDiv = null;
    streamingText = '';
    streamOutputCompleted = true;  // 标记本次对话已通过流式输出完成

    console.log('[流式输出] 结束');
}

function addImage(artifactId, label = '二维流场云图') {
    const imageUrl = artifactDownloadUrl(artifactId);
    if (!imageUrl) {
        console.warn('[Artifact] 忽略无效的图片 Artifact:', artifactId);
        return;
    }
    if (chatContainer.querySelector(`[data-image-artifact-id="${artifactId}"]`)) {
        return;
    }
    const messageDiv = document.createElement('div');
    messageDiv.className = 'message assistant';
    messageDiv.dataset.imageArtifactId = artifactId;

    const contentDiv = document.createElement('div');
    contentDiv.className = 'message-content';

    const img = document.createElement('img');
    img.src = imageUrl;
    img.className = 'viz-image';
    img.alt = String(label || '二维流场云图');
    img.title = String(label || '二维流场云图');

    contentDiv.appendChild(img);
    messageDiv.appendChild(contentDiv);
    chatContainer.appendChild(messageDiv);
    chatContainer.scrollTop = chatContainer.scrollHeight;
}
