/**
 * 前端国际化模块 - 支持中英文双语切换
 * 
 * 使用方法:
 *   1. 在HTML中使用 data-i18n 属性标记需要翻译的元素
 *      <span data-i18n="welcome">欢迎使用</span>
 *   
 *   2. 在JS中使用 t() 函数获取翻译
 *      const msg = t('design_completed');
 *   
 *   3. 切换语言
 *      switchLanguage('en');
 */

// ==================== 翻译配置 ====================

const I18N = {
    // 当前语言
    currentLang: localStorage.getItem('blade_agent_lang') || 'zh',
    
    // 翻译表
    translations: {
        "agent_short_geometry": {"zh": "几何", "en": "Geometry"},
        "agent_short_visualize": {"zh": "展示", "en": "Visualize"},
        "cancel_graph": {"zh": "取消任务", "en": "Cancel task"},
        // ==================== 页面标题和状态 ====================
        "page_title": {
            "zh": "航空发动机生成式设计平台",
            "en": "Aircraft Engine Generative Design Platform"
        },
        "status_active": {
            "zh": "多智能体协作中",
            "en": "Multi-Agent Collaboration Active"
        },
        "planning_mode_label": {
            "zh": "思考模式",
            "en": "Thinking mode"
        },
        "planning_mode_deep": {
            "zh": "深度思考",
            "en": "Deep thinking"
        },
        "planning_mode_fast": {
            "zh": "快速模式",
            "en": "Fast mode"
        },
        "planning_mode_deep_title": {
            "zh": "开启 DeepSeek 原生思考",
            "en": "Enable DeepSeek native thinking"
        },
        "planning_mode_fast_title": {
            "zh": "关闭 DeepSeek 原生思考",
            "en": "Disable DeepSeek native thinking"
        },
        "planning_mode_deep_hint": {
            "zh": "开启模型原生思考，逐步调用工具",
            "en": "Native thinking enabled; iterative tool use"
        },
        "planning_mode_fast_hint": {
            "zh": "关闭模型原生思考，逐步调用工具",
            "en": "Native thinking disabled; iterative tool use"
        },
        "full_access_mode": {
            "zh": "完全访问",
            "en": "Full access"
        },
        "full_access_mode_off_title": {
            "zh": "开启后，本会话的压气机、涡轮和燃烧室求解将按已规划边界自动启动",
            "en": "Enable automatic solver launch for this session once component boundaries are ready"
        },
        "full_access_mode_on_title": {
            "zh": "已开启：本会话的工程求解将自动启动；点击恢复逐次确认",
            "en": "Enabled: engineering solvers start automatically in this session; click to restore confirmations"
        },
        "welcome": {
            "zh": "👋 从航空发动机整机设计开始",
            "en": "👋 Start with the Complete Aircraft Engine"
        },
        "welcome_desc": {
            "zh": "所有请求先交给总师；可提供总体目标、已有方案或完整部件参数，由总师组织相关专家逐步处理。",
            "en": "Every request starts with the Chief. Provide overall targets, an existing scheme or complete component parameters; the Chief delegates to the appropriate experts."
        },
        "welcome_kicker": {
            "zh": "目标驱动整机协同设计",
            "en": "Target-Driven Whole-Engine Co-Design"
        },
        "welcome_recommended": {
            "zh": "推荐起点",
            "en": "Start here"
        },
        "welcome_flow_label": {
            "zh": "推荐流程：",
            "en": "Recommended flow:"
        },
        "welcome_flow_desc": {
            "zh": "先完成总体设计，再按总体派生的目标和边界开展三个部件设计。",
            "en": "Complete the overall design first, then design each component from the derived targets and interfaces."
        },
        "welcome_overall_title": {
            "zh": "总体设计",
            "en": "Overall Design"
        },
        "welcome_overall_desc": {
            "zh": "总体设计、性能计算、弱耦合与装配展示",
            "en": "Overall design, performance calculation, weak coupling and assembly views"
        },
        "welcome_compressor_title": {
            "zh": "压气机设计",
            "en": "Compressor Design"
        },
        "welcome_compressor_desc": {
            "zh": "压气机生成式设计、建模、仿真及优化",
            "en": "Generative compressor design, modeling, simulation and optimization"
        },
        "welcome_combustion_title": {
            "zh": "燃烧室设计",
            "en": "Combustor Design"
        },
        "welcome_combustion_desc": {
            "zh": "燃烧室库选型、几何导出、展示与 Fluent 仿真",
            "en": "Combustor library selection, geometry export, visualization and Fluent simulation"
        },
        "welcome_turbine_title": {
            "zh": "涡轮设计",
            "en": "Turbine Design"
        },
        "welcome_turbine_desc": {
            "zh": "涡轮生成式设计、建模、仿真及优化",
            "en": "Generative turbine design, modeling, simulation and optimization"
        },

        // ==================== Agent名称 ====================
        "agent_coordinator": {
            "zh": "任务规划智能体 - 任务调度",
            "en": "Task Planning Agent - Task Dispatch"
        },
        "agent_design": {
            "zh": "生成式设计智能体 - CDDPM",
            "en": "Generative Design Agent - CDDPM"
        },
        "agent_evaluate": {
            "zh": "性能评估智能体 - TeM",
            "en": "Performance Evaluation Agent - TeM"
        },
        "agent_optimize": {
            "zh": "优化智能体 - LLM/GA/PSO",
            "en": "Optimization Agent - LLM/GA/PSO"
        },
        "agent_simulate": {
            "zh": "物理验证智能体 - CFD/FEA",
            "en": "Physics Validation Agent - CFD/FEA"
        },
        "agent_chat": {
            "zh": "知识综合智能体 - Q&A",
            "en": "Knowledge Synthesis Agent - Q&A"
        },
        
        // ==================== Agent短名称（侧边栏） ====================
        "agent_short_coordinator": {
            "zh": "规划",
            "en": "Plan"
        },
        "agent_short_design": {
            "zh": "设计",
            "en": "Design"
        },
        "agent_short_evaluate": {
            "zh": "评估",
            "en": "Eval"
        },
        "agent_short_optimize": {
            "zh": "优化",
            "en": "Optim"
        },
        "agent_short_simulate": {
            "zh": "验证",
            "en": "Valid"
        },
        "agent_short_chat": {
            "zh": "知识",
            "en": "Know"
        },

        // ==================== 输入和按钮 ====================
        "input_placeholder": {
            "zh": "输入您的设计需求...",
            "en": "Enter your design requirements..."
        },
        "btn_send": {
            "zh": "发送",
            "en": "Send"
        },
        "btn_save_test": {
            "zh": "保存并测试连接",
            "en": "Save & Test Connection"
        },
        
        // ==================== 示例提示 ====================
        "hint_design": {
            "zh": "💡 输入飞行工况、燃料牌号 RP3、目标推力和压气机进口实际流量，生成总体方案",
            "en": "💡 Enter the flight condition, RP3 fuel, target thrust and actual compressor inlet flow to generate overall schemes"
        },
        "hint_evaluate": {
            "zh": "📊 查看总体方案及派生的部件设计需求与进出口条件",
            "en": "📊 Review the overall scheme and its derived component targets and interfaces"
        },
        "hint_visualize": {
            "zh": "🎨 进入压气机、燃烧室或涡轮工作区开展部件设计",
            "en": "🎨 Open the compressor, combustor or turbine workspace for component design"
        },
        "config_hint": {
            "zh": "请先在右侧配置API设置，然后开始提问。",
            "en": "Please configure API settings on the right first, then start asking."
        },
        
        // ==================== 结果面板 ====================
        "results_preview": {
            "zh": "结果预览",
            "en": "Results Preview"
        },
        "awaiting_task": {
            "zh": "等待任务执行",
            "en": "Awaiting task execution"
        },
        "scheme_preview": {
            "zh": "🔍 方案预览",
            "en": "🔍 Scheme Preview"
        },
        "no_schemes": {
            "zh": "暂无方案",
            "en": "No schemes yet"
        },
        "schemes_hint": {
            "zh": "生成设计后将在此显示",
            "en": "Schemes will appear here after generation"
        },
        "n_schemes": {
            "zh": "{n}个方案",
            "en": "{n} schemes"
        },
        "viz_results": {
            "zh": "可视化结果",
            "en": "Visualization Results"
        },
        "no_results": {
            "zh": "暂无结果",
            "en": "No results"
        },
        "results_hint": {
            "zh": "执行任务后在此显示",
            "en": "Results will appear after task execution"
        },
        "n_images": {
            "zh": "{n} 张",
            "en": "{n} images"
        },
        
        // ==================== 配置面板 ====================
        "config_logs": {
            "zh": "配置与日志",
            "en": "Configuration & Logs"
        },
        "click_to_expand": {
            "zh": "点击展开",
            "en": "Click to expand"
        },
        "click_to_collapse": {
            "zh": "点击折叠",
            "en": "Click to collapse"
        },
        "chief_agent": {
            "zh": "总师智能体",
            "en": "Chief Engineer Agent"
        },
        "overall_agent": {
            "zh": "总体智能体",
            "en": "Overall Agent"
        },
        "compressor_agent": {
            "zh": "压气机智能体",
            "en": "Compressor Agent"
        },
        "combustion_agent": {
            "zh": "燃烧室智能体",
            "en": "Combustor Agent"
        },
        "turbine_agent": {
            "zh": "涡轮智能体",
            "en": "Turbine Agent"
        },
        "api_config": {
            "zh": "API 配置",
            "en": "API Configuration"
        },
        "system_config": {
            "zh": "系统配置",
            "en": "System settings"
        },
        "reset_panel_layout": {
            "zh": "恢复 3:2:1 布局",
            "en": "Reset layout to 3:2:1"
        },
        "api_provider": {
            "zh": "API 提供商",
            "en": "API Provider"
        },
        "api_key": {
            "zh": "API Key",
            "en": "API Key"
        },
        "base_url": {
            "zh": "Base URL",
            "en": "Base URL"
        },
        "model_name": {
            "zh": "模型名称",
            "en": "Model Name"
        },
        "provider_deepseek": {
            "zh": "DeepSeek（推荐）",
            "en": "DeepSeek (Recommended)"
        },
        "provider_openai": {
            "zh": "OpenAI",
            "en": "OpenAI"
        },
        "provider_siliconflow": {
            "zh": "硅基流动",
            "en": "SiliconFlow"
        },
        "provider_custom": {
            "zh": "自定义",
            "en": "Custom"
        },
        
        // ==================== 协作流程 ====================
        "collab_flow": {
            "zh": "协作流程",
            "en": "Collaboration Flow"
        },
        "running": {
            "zh": "执行中",
            "en": "Running"
        },
        "task_queue": {
            "zh": "任务序列：",
            "en": "Task Queue:"
        },
        "waiting_task": {
            "zh": "等待任务开始",
            "en": "Waiting for task"
        },
        "analyzing_intent": {
            "zh": "分析用户意图...",
            "en": "Analyzing user intent..."
        },
        
        // ==================== 进度和状态 ====================
        "processing": {
            "zh": "处理中...",
            "en": "Processing..."
        },
        "thinking_process": {
            "zh": "思考过程",
            "en": "Thinking Process"
        },
        "initializing": {
            "zh": "初始化中...",
            "en": "Initializing..."
        },
        "api_ready": {
            "zh": "✅ LLM 已就绪",
            "en": "✅ LLM Ready"
        },
        "model_label": {
            "zh": "模型",
            "en": "Model"
        },
        "config_source": {
            "zh": "配置来源: .env",
            "en": "Configuration: .env"
        },
        "system_ready": {
            "zh": "LLM 已就绪，可以开始对话",
            "en": "LLM ready, you can start chatting"
        },
        "ready_hint": {
            "zh": "✅ LLM 已就绪；工程能力状态请见配置面板。",
            "en": "✅ LLM ready; check engineering capabilities in the configuration panel."
        },
        
        // ==================== 仿真相关 ====================
        "cfd_progress": {
            "zh": "CFD仿真进行中...",
            "en": "CFD Simulation in Progress..."
        },
        "sim_geometry": {
            "zh": "几何生成",
            "en": "Geometry Generation"
        },
        "sim_mesh_pre": {
            "zh": "网格前处理",
            "en": "Mesh Pre-processing"
        },
        "sim_solve": {
            "zh": "CFD求解",
            "en": "CFD Solving"
        },
        "sim_post": {
            "zh": "后处理",
            "en": "Post-processing"
        },
        "sim_viz": {
            "zh": "仿真可视化",
            "en": "Simulation Visualization"
        },
        "pause_solver": {
            "zh": "提前结束",
            "en": "End Early"
        },
        "stopping": {
            "zh": "正在停止...",
            "en": "Stopping..."
        },
        "waiting_stop": {
            "zh": "等待停止中...",
            "en": "Waiting to stop..."
        },
        
        // ==================== 3D交互 ====================
        "view_3d": {
            "zh": "3D交互",
            "en": "3D Interactive"
        },
        "view_2d": {
            "zh": "2D图片",
            "en": "2D Image"
        },
        "mouse_hint": {
            "zh": "🖱️ 拖拽旋转 | 滚轮缩放 | 右键平移",
            "en": "🖱️ Drag to rotate | Scroll to zoom | Right-click to pan"
        },
        "switched_scheme": {
            "zh": "✅ 已切换到新方案",
            "en": "✅ Switched to new scheme"
        },
        
        // ==================== 任务类型标签 ====================
        "task_design_gen": {
            "zh": "设计生成",
            "en": "Design Generation"
        },
        "task_opt_iter": {
            "zh": "优化迭代",
            "en": "Optimization Iteration"
        },
        "task_visualization": {
            "zh": "可视化",
            "en": "Visualization"
        },
        
        // ==================== 可视化服务 ====================
        "flowfield_ready": {
            "zh": "流场可视化服务已就绪",
            "en": "Flow Field Visualization Service Ready"
        },
        "open_flowfield": {
            "zh": "打开流场可视化",
            "en": "Open Flow Visualization"
        },
        "structural_ready": {
            "zh": "结构强度可视化服务已就绪",
            "en": "Structural Analysis Visualization Ready"
        },
        "open_stress": {
            "zh": "打开应力可视化",
            "en": "Open Stress Visualization"
        },
        "viz_support_cfd": {
            "zh": "支持：🖱️ 拖拽旋转 | 滚轮缩放 | 激波/泄漏流检测",
            "en": "Supports: 🖱️ Drag to rotate | Scroll to zoom | Shock/leak detection"
        },
        "viz_support_structural": {
            "zh": "支持：🖱️ 拖拽旋转 | 滚轮缩放 | 应力分布查看",
            "en": "Supports: 🖱️ Drag to rotate | Scroll to zoom | Stress distribution"
        },
        "click_open_viz": {
            "zh": "点击按钮将在新窗口中打开完整可视化界面",
            "en": "Click the button to open full visualization in a new window"
        },
        
        // ==================== 监控页面 ====================
        "cfd_monitor": {
            "zh": "CFD求解收敛监控",
            "en": "CFD Convergence Monitor"
        },
        "monitor_opened": {
            "zh": "监控页面已在新浏览器窗口打开",
            "en": "Monitor page opened in new browser window"
        },
        "click_open_monitor": {
            "zh": "点击这里打开监控页面",
            "en": "Click here to open monitor page"
        },
        "pause_hint": {
            "zh": "⏹️ 点击上方“提前结束”可安全结束仿真",
            "en": "⏹️ Click 'End Early' above to safely end the simulation"
        },
        "solver_stopping": {
            "zh": "正在停止CFD求解...",
            "en": "Stopping CFD solver..."
        },
        "solver_stopping_desc": {
            "zh": "正在向求解器发送停止信号，这可能需要几十秒时间<br>请耐心等待，不要关闭窗口",
            "en": "Sending stop signal to solver, this may take a few seconds<br>Please wait patiently, do not close the window"
        },
        "solver_safe_stop": {
            "zh": "求解器正在安全停止...",
            "en": "Solver is safely stopping..."
        },
        "solver_safe_stop_desc": {
            "zh": "CFX求解器正在保存当前结果并安全退出<br>请稍候，这可能需要30-60秒",
            "en": "CFX solver is saving current results and safely exiting<br>Please wait, this may take 30-60 seconds"
        },
        
        // ==================== 表格相关 ====================
        "table_scheme": {
            "zh": "方案",
            "en": "Scheme"
        },
        "table_version": {
            "zh": "版本",
            "en": "Version"
        },
        "table_status": {
            "zh": "状态",
            "en": "Status"
        },
        "table_generated": {
            "zh": "已生成",
            "en": "Generated"
        },
        "scheme_n": {
            "zh": "方案{n}",
            "en": "Scheme {n}"
        },
        "scheme_n_v": {
            "zh": "方案{n} v{v}",
            "en": "Scheme {n} v{v}"
        },
        "param_error": {
            "zh": "参数错误",
            "en": "Parameter Error"
        },
        
        // ==================== 协作日志动作（前端显示） ====================
        "action_analyze_intent": {
            "zh": "正在解析您的需求...",
            "en": "Parsing your requirements..."
        },
        "action_dispatch_design": {
            "zh": "任务分配 → 叶片设计",
            "en": "Task Assignment → Blade Design"
        },
        "action_dispatch_eval": {
            "zh": "任务分配 → 性能评估",
            "en": "Task Assignment → Performance Evaluation"
        },
        "action_dispatch_opt": {
            "zh": "任务分配 → 设计优化",
            "en": "Task Assignment → Design Optimization"
        },
        "action_dispatch_viz": {
            "zh": "任务分配 → 3D可视化",
            "en": "Task Assignment → 3D Visualization"
        },
        "action_dispatch_sim": {
            "zh": "任务分配 → CFD仿真分析",
            "en": "Task Assignment → CFD Simulation Analysis"
        },
        "action_dispatch_chat": {
            "zh": "任务分配 → 对话交互",
            "en": "Task Assignment → Chat Interaction"
        },
        
        // ==================== 语言切换 ====================
        "lang_zh": {
            "zh": "中文",
            "en": "中文"
        },
        "lang_en": {
            "zh": "English",
            "en": "English"
        },
    },
    
    // agentInfo 映射（用于 JS 中动态引用）
    agentInfoMap: {
        "zh": {
            'coordinator': { icon: '🎯', name: '任务规划', nodeId: 'node-coordinator' },
            'design_expert': { icon: '🔧', name: '生成式设计', nodeId: 'node-design' },
            'evaluation_expert': { icon: '📊', name: '性能评估', nodeId: 'node-evaluate' },
            'optimization_expert': { icon: '⚡', name: '优化', nodeId: 'node-optimize' },
            'visualization_expert': { icon: '🎨', name: '可视化', nodeId: 'node-visualize' },
            'simulation_expert': { icon: '🔬', name: '物理验证', nodeId: 'node-simulate' },
            'chat_expert': { icon: '💬', name: '知识综合', nodeId: 'node-chat' },
            'user_interface': { icon: '👤', name: '用户', nodeId: null }
        },
        "en": {
            'coordinator': { icon: '🎯', name: 'Task Planning', nodeId: 'node-coordinator' },
            'design_expert': { icon: '🔧', name: 'Generative Design', nodeId: 'node-design' },
            'evaluation_expert': { icon: '📊', name: 'Performance Eval', nodeId: 'node-evaluate' },
            'optimization_expert': { icon: '⚡', name: 'Optimization', nodeId: 'node-optimize' },
            'visualization_expert': { icon: '🎨', name: 'Visualization', nodeId: 'node-visualize' },
            'simulation_expert': { icon: '🔬', name: 'Physics Validation', nodeId: 'node-simulate' },
            'chat_expert': { icon: '💬', name: 'Knowledge', nodeId: 'node-chat' },
            'user_interface': { icon: '👤', name: 'User', nodeId: null }
        }
    },
    
    // 动作描述映射
    actionDescMap: {
        "zh": {
            '分析用户意图': '正在解析您的需求...',
            '分派设计任务': '任务分配 → 叶片设计',
            '分派评估任务': '任务分配 → 性能评估',
            '分派优化任务': '任务分配 → 设计优化',
            '分派可视化任务': '任务分配 → 3D可视化',
            '分派CFD仿真任务': '任务分配 → CFD仿真分析',
            '分派闲聊任务': '任务分配 → 对话交互'
        },
        "en": {
            '分析用户意图': 'Parsing your requirements...',
            '分派设计任务': 'Task Assignment → Blade Design',
            '分派评估任务': 'Task Assignment → Performance Evaluation',
            '分派优化任务': 'Task Assignment → Design Optimization',
            '分派可视化任务': 'Task Assignment → 3D Visualization',
            '分派CFD仿真任务': 'Task Assignment → CFD Simulation Analysis',
            '分派闲聊任务': 'Task Assignment → Chat Interaction'
        }
    }
};

// ==================== 核心函数 ====================

/**
 * 获取翻译文本
 * @param {string} key - 翻译键名
 * @param {object} params - 可选的替换参数 {n: 5} 会替换 {n}
 * @returns {string} 翻译后的文本
 */
function t(key, params = {}) {
    const lang = I18N.currentLang;
    const translation = I18N.translations[key];
    
    if (!translation) {
        console.warn(`[i18n] Translation key not found: ${key}`);
        return key;
    }
    
    let text = translation[lang] || translation['zh'] || key;
    
    // 替换参数
    if (params && Object.keys(params).length > 0) {
        for (const [param, value] of Object.entries(params)) {
            text = text.replace(new RegExp(`\\{${param}\\}`, 'g'), value);
        }
    }
    
    return text;
}

/**
 * 切换语言
 * @param {string} lang - 语言代码 ('zh' 或 'en')
 */
function switchLanguage(lang) {
    if (lang !== 'zh' && lang !== 'en') {
        console.warn(`[i18n] Invalid language: ${lang}`);
        return;
    }
    
    I18N.currentLang = lang;
    localStorage.setItem('blade_agent_lang', lang);
    
    // 更新所有带 data-i18n 属性的元素
    updateAllTranslations();
    
    // 更新语言切换按钮状态
    updateLanguageButtons();
    
    // 触发自定义事件，让其他组件可以响应语言变化
    document.dispatchEvent(new CustomEvent('languageChanged', { detail: { lang } }));
    
    console.log(`[i18n] Language switched to: ${lang}`);
}

/**
 * 更新所有带 data-i18n 属性的元素
 */
function getElementTranslationParams(el) {
    const rawParams = el.getAttribute('data-i18n-params');
    if (!rawParams) return {};

    try {
        const params = JSON.parse(rawParams);
        if (params && typeof params === 'object' && !Array.isArray(params)) {
            return params;
        }
    } catch (error) {
        console.warn('[i18n] Invalid data-i18n-params:', rawParams, error);
    }

    return {};
}

function updateAllTranslations() {
    // 更新文本内容
    document.querySelectorAll('[data-i18n]').forEach(el => {
        const key = el.getAttribute('data-i18n');
        const translation = t(key, getElementTranslationParams(el));
        
        // 检查是否包含HTML标签
        if (translation.includes('<') && translation.includes('>')) {
            el.innerHTML = translation;
        } else {
            el.textContent = translation;
        }
    });
    
    // 更新placeholder
    document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
        const key = el.getAttribute('data-i18n-placeholder');
        el.placeholder = t(key);
    });
    
    // 更新title属性
    document.querySelectorAll('[data-i18n-title]').forEach(el => {
        const key = el.getAttribute('data-i18n-title');
        el.title = t(key);
    });
}

/**
 * 更新语言切换按钮状态
 */
function updateLanguageButtons() {
    const lang = I18N.currentLang;
    
    document.querySelectorAll('.lang-btn').forEach(btn => {
        const btnLang = btn.getAttribute('data-lang');
        if (btnLang === lang) {
            btn.classList.add('active');
        } else {
            btn.classList.remove('active');
        }
    });
}

/**
 * 获取当前语言
 * @returns {string} 当前语言代码
 */
function getCurrentLang() {
    return I18N.currentLang;
}

/**
 * 获取Agent信息（根据当前语言）
 * @param {string} agentKey - Agent键名
 * @returns {object} Agent信息对象 {icon, name, nodeId}
 */
function getAgentInfo(agentKey) {
    const lang = I18N.currentLang;
    const agentMap = I18N.agentInfoMap[lang] || I18N.agentInfoMap['zh'];
    return agentMap[agentKey] || { icon: '❓', name: agentKey, nodeId: null };
}

/**
 * 获取所有Agent信息映射（根据当前语言）
 * @returns {object} Agent信息映射
 */
function getAgentInfoMap() {
    const lang = I18N.currentLang;
    return I18N.agentInfoMap[lang] || I18N.agentInfoMap['zh'];
}

/**
 * 获取动作描述（根据当前语言）
 * @param {string} action - 原始动作文本（中文）
 * @returns {string} 翻译后的动作描述
 */
function getActionDescription(action) {
    const lang = I18N.currentLang;
    const actionMap = I18N.actionDescMap[lang] || I18N.actionDescMap['zh'];
    return actionMap[action] || action;
}

// ==================== 初始化 ====================

/**
 * 初始化国际化模块
 */
function initI18n() {
    // 从localStorage恢复语言设置
    const savedLang = localStorage.getItem('blade_agent_lang');
    if (savedLang && (savedLang === 'zh' || savedLang === 'en')) {
        I18N.currentLang = savedLang;
    }
    
    // 初始更新所有翻译
    updateAllTranslations();
    updateLanguageButtons();
    
    console.log(`[i18n] Initialized with language: ${I18N.currentLang}`);
}

// 页面加载完成后初始化
document.addEventListener('DOMContentLoaded', initI18n);

// ==================== 导出 ====================
// 这些函数可以在全局使用
window.t = t;
window.switchLanguage = switchLanguage;
window.getCurrentLang = getCurrentLang;
window.getAgentInfo = getAgentInfo;
window.getAgentInfoMap = getAgentInfoMap;
window.getActionDescription = getActionDescription;
window.I18N = I18N;
