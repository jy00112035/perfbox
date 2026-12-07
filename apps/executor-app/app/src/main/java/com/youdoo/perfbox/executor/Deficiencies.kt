package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.text.InputFilter
import android.view.Gravity
import android.view.View
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView

/**
 * 缺陷与阻塞的类型字典、文案和填写弹层。
 * 字典以设计方案附录 A 与 5.6 为准：App 只显示中文，提交英文码。
 */
object Deficiencies {
    val SEVERITIES: List<Pair<String, String>> = listOf(
        "blocker" to "致命",
        "critical" to "严重",
        "major" to "一般",
        "minor" to "轻微",
        "trivial" to "建议"
    )

    /** 附录 A：阻塞类型七项，顺序固定，不预选。 */
    val BLOCK_TYPES: List<Pair<String, String>> = listOf(
        "env_not_ready" to "环境未就绪",
        "device_issue" to "设备问题",
        "prerequisite_failed" to "前置用例未通过",
        "data_missing" to "测试数据缺失",
        "version_issue" to "版本问题",
        "requirement_unclear" to "需求不明确",
        "other" to "其他"
    )

    /** 出现概率五档，顺序固定；默认「偶现」，不替测试员夸大或淡化问题。 */
    val PROBABILITIES: List<Pair<String, String>> = listOf(
        "always" to "必现",
        "high" to "高概率",
        "occasional" to "偶现",
        "rare" to "极低",
        "once" to "仅遇到一次"
    )

    /** 新建缺陷时预置到问题描述里的模板，可编辑、可整段删掉。 */
    const val DESCRIPTION_TEMPLATE = """【预置条件】

【问题描述】

【测试步骤】
1、
2、
3、

【预期结果】

【测试结果】"""

    /** 模板里的段落标题与预填编号行；判定「描述是否真的写了」时全部剥掉。 */
    private val TEMPLATE_HEADERS =
        listOf("【预置条件】", "【问题描述】", "【测试步骤】", "【预期结果】", "【测试结果】")
    private val NUMBERED_LINE = Regex("""\d+、""")

    /**
     * 去掉模板骨架后剩下的有效文字。预填模板不算「填写」，
     * 只有用户自己补进去的正文才让描述通过必填校验。
     */
    fun effectiveDescription(raw: String): String {
        var text = raw
        TEMPLATE_HEADERS.forEach { text = text.replace(it, "") }
        text = text.lines()
            .filterNot { NUMBERED_LINE.matches(it.trim()) }
            .joinToString("\n")
        return text.trim()
    }

    private const val MAX_TITLE = 200
    private const val MAX_DESCRIPTION = 4000
    private const val MAX_STEPS = 2000
    private const val MAX_BLOCK_NOTE = 500

    fun severityLabel(code: String): String =
        SEVERITIES.firstOrNull { it.first == code }?.second ?: code.ifEmpty { "一般" }

    fun probabilityLabel(code: String): String =
        if (code.isEmpty()) "未标注"
        else PROBABILITIES.firstOrNull { it.first == code }?.second ?: code

    fun blockTypeLabel(code: String): String =
        BLOCK_TYPES.firstOrNull { it.first == code }?.second ?: code

    fun severityColor(code: String): Int = when (code) {
        "blocker", "critical" -> Ui.FAIL
        "major" -> Ui.WARN
        else -> Ui.MUTED
    }

    /** 缺陷卡片上的两行摘要（描述可能很长）。 */
    fun summary(bug: PendingBug): String {
        val text = ResultPayload.descriptionOf(bug).replace('\n', ' ')
        return if (text.length > 60) text.take(60) + "…" else text
    }

    /** 新建缺陷的描述初值：固定模板，测试员按段填；可整段删掉自己写。 */
    private fun newDescription(): String = DESCRIPTION_TEMPLATE

    /**
     * 缺陷表单：标题、描述、严重程度、出现概率、具体次数、测试环境、复现步骤。
     * 关联用例 / 版本 / 模块 / 执行人 / run 由服务端补，client_uid 自动生成。
     */
    fun showBugEditor(
        activity: Activity,
        existing: PendingBug?,
        defaultTitle: String,
        onCancel: (() -> Unit)? = null,
        onSave: (PendingBug) -> Unit
    ) {
        val pad = Ui.dp(activity, 16)
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, Ui.dp(activity, 4), pad, 0)
        }

        box.addView(label(activity, "标题*（必填）"))
        val title = edit(activity, "一句话说明问题", existing?.title ?: defaultTitle, singleLine = true)
        title.filters = arrayOf(InputFilter.LengthFilter(MAX_TITLE))
        box.addView(title)

        box.addView(label(activity, "问题描述*（必填，模板内容不算）"))
        val description = edit(
            activity, "现象、预期、实际",
            existing?.description ?: newDescription(),
            singleLine = false
        )
        description.filters = arrayOf(InputFilter.LengthFilter(MAX_DESCRIPTION))
        box.addView(description)

        box.addView(label(activity, "严重程度"))
        val severity = Spinner(activity).apply {
            adapter = ArrayAdapter(
                activity,
                android.R.layout.simple_spinner_item,
                SEVERITIES.map { it.second }
            ).apply { setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item) }
            val current = existing?.severity ?: "major"
            setSelection(SEVERITIES.indexOfFirst { it.first == current }.coerceAtLeast(0))
        }
        box.addView(severity)

        box.addView(label(activity, "出现概率"))
        val probability = Spinner(activity).apply {
            adapter = ArrayAdapter(
                activity,
                android.R.layout.simple_spinner_item,
                PROBABILITIES.map { it.second }
            ).apply { setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item) }
            val current = existing?.probability ?: PendingBug.DEFAULT_PROBABILITY
            setSelection(
                PROBABILITIES.indexOfFirst { it.first == current }
                    .takeIf { it >= 0 }
                    ?: PROBABILITIES.indexOfFirst { it.first == PendingBug.DEFAULT_PROBABILITY }
            )
        }
        box.addView(probability)

        box.addView(label(activity, "具体次数（选填，最多 ${ResultPayload.MAX_PROBABILITY_DETAIL} 字）"))
        val probabilityDetail = edit(
            activity, "例如：10 次中 3 次", existing?.probabilityDetail.orEmpty(), singleLine = true
        )
        probabilityDetail.filters =
            arrayOf(InputFilter.LengthFilter(ResultPayload.MAX_PROBABILITY_DETAIL))
        box.addView(probabilityDetail)

        box.addView(label(activity, "测试环境（选填，最多 ${ResultPayload.MAX_ENVIRONMENT} 字）"))
        val environment = edit(
            activity, "例如：测试环境 v1.8.2 / 小程序真机", existing?.environment.orEmpty(),
            singleLine = false
        )
        environment.filters = arrayOf(InputFilter.LengthFilter(ResultPayload.MAX_ENVIRONMENT))
        box.addView(environment)

        box.addView(label(activity, "复现步骤（选填）"))
        val steps = edit(activity, "1. …\n2. …", existing?.reproSteps.orEmpty(), singleLine = false)
        steps.filters = arrayOf(InputFilter.LengthFilter(MAX_STEPS))
        box.addView(steps)

        box.addView(
            Ui.text(
                activity,
                "用例、版本、模块、执行人和这次运行由服务端自动关联；标题最多 $MAX_TITLE 字，描述最多 $MAX_DESCRIPTION 字。",
                11f, Ui.MUTED
            ).apply { setPadding(0, Ui.dp(activity, 8), 0, 0) }
        )
        val error = Ui.text(activity, "", 12f, Ui.FAIL).apply {
            setPadding(0, Ui.dp(activity, 8), 0, 0)
            visibility = View.GONE
        }
        box.addView(error)
        // 表单比屏幕长，报错在底部；弹红字时把内容滚下去，保证用户看得见。
        val scroll = ScrollView(activity).apply { addView(box) }
        fun showError(message: String) {
            error.text = message
            error.visibility = View.VISIBLE
            scroll.post { scroll.fullScroll(View.FOCUS_DOWN) }
        }
        fun clearError() {
            error.text = ""
            error.visibility = View.GONE
        }
        // 改动输入后清掉上一次的报错，避免旧红字一直挂着。
        title.addTextChangedListener(simpleWatcher { clearError() })
        description.addTextChangedListener(simpleWatcher { clearError() })

        val dialog = AlertDialog.Builder(activity)
            .setTitle(if (existing == null) "添加缺陷" else "编辑缺陷")
            .setView(scroll)
            .setPositiveButton("保存", null)
            .setNegativeButton("取消") { _, _ -> onCancel?.invoke() }
            .create()
        dialog.setOnCancelListener { onCancel?.invoke() }
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val t = title.text.toString().trim()
                val d = description.text.toString().trim()
                if (t.isEmpty()) {
                    showError("请填写缺陷标题")
                    title.requestFocus()
                    return@setOnClickListener
                }
                // 新建时标题是预填的「用例名 + 失败」，原样不动视为没填。
                if (existing == null && t == defaultTitle.trim()) {
                    showError("请填写缺陷标题（不能直接沿用默认标题）")
                    title.requestFocus()
                    return@setOnClickListener
                }
                // 模板骨架不算填写：剥掉段落标题和编号空行后必须有正文。
                if (effectiveDescription(d).isEmpty()) {
                    showError("请填写问题描述（模板内容不算）")
                    description.requestFocus()
                    return@setOnClickListener
                }
                val severityCode = SEVERITIES[severity.selectedItemPosition.coerceIn(0, SEVERITIES.size - 1)].first
                val probabilityCode =
                    PROBABILITIES[probability.selectedItemPosition.coerceIn(0, PROBABILITIES.size - 1)].first
                val bug = PendingBug.create(
                    title = t,
                    description = d,
                    severity = severityCode,
                    reproSteps = steps.text.toString().trim(),
                    clientUid = existing?.clientUid ?: java.util.UUID.randomUUID().toString(),
                    probability = probabilityCode,
                    probabilityDetail = probabilityDetail.text.toString().trim(),
                    environment = environment.text.toString().trim()
                )
                onSave(bug)
                dialog.dismiss()
            }
        }
        dialog.show()
    }

    /**
     * 阻塞弹层：七个单选项 + 描述多行，两者都齐全才能提交。
     * 不预选任何类型，避免手快直接提交。
     */
    fun showBlockPicker(
        activity: Activity,
        blockType: String,
        note: String,
        onConfirm: (type: String, note: String) -> Unit
    ) {
        val pad = Ui.dp(activity, 16)
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, Ui.dp(activity, 4), pad, 0)
        }
        box.addView(label(activity, "阻塞类型（七项选一项）"))

        val group = RadioGroup(activity).apply { orientation = RadioGroup.VERTICAL }
        BLOCK_TYPES.forEach { (code, label) ->
            group.addView(RadioButton(activity).apply {
                id = View.generateViewId()
                text = label
                textSize = 14f
                tag = code
                isChecked = code == blockType
            })
        }
        box.addView(group)

        val descLabel = label(activity, "描述（必填，最多 $MAX_BLOCK_NOTE 字）")
        box.addView(descLabel)
        val noteInput = edit(activity, "说明具体阻塞原因", note, singleLine = false)
        noteInput.filters = arrayOf(InputFilter.LengthFilter(MAX_BLOCK_NOTE))
        box.addView(noteInput)

        val error = Ui.text(activity, "", 11f, Ui.FAIL).apply {
            setPadding(0, Ui.dp(activity, 6), 0, 0)
        }
        box.addView(error)

        val selectedType = { ->
            val checked = group.findViewById<RadioButton>(group.checkedRadioButtonId)
            checked?.tag as? String ?: ""
        }
        /** 输入变化只更新计数并清掉旧的报错；校验在点「提交阻塞」时做。 */
        fun refresh() {
            descLabel.text = "描述（必填，${noteInput.length()}/$MAX_BLOCK_NOTE）"
            if (selectedType().isNotEmpty() && noteInput.text.toString().trim().isNotEmpty()) {
                error.text = ""
            }
        }
        group.setOnCheckedChangeListener { _, _ -> refresh() }
        noteInput.addTextChangedListener(simpleWatcher { refresh() })

        val dialog = AlertDialog.Builder(activity)
            .setTitle("标记为阻塞")
            .setMessage("提交后本次执行会结单，不进入缺陷库，单独统计阻塞率。")
            .setView(ScrollView(activity).apply { addView(box) })
            .setPositiveButton("提交阻塞", null)
            .setNegativeButton("取消", null)
            .create()
        dialog.setOnShowListener {
            refresh()
            // 「提交阻塞」始终可点：缺类型 / 缺描述就地红字提示，不静默置灰。
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val type = selectedType()
                val text = noteInput.text.toString().trim()
                if (type.isEmpty()) {
                    error.text = "请选择阻塞类型"
                    return@setOnClickListener
                }
                if (text.isEmpty()) {
                    error.text = "请填写阻塞描述"
                    return@setOnClickListener
                }
                onConfirm(type, text)
                dialog.dismiss()
            }
        }
        dialog.show()
    }

    // ---- 小部件 -----------------------------------------------------------

    private fun label(activity: Activity, text: String): TextView =
        Ui.text(activity, text, 12f, Ui.MUTED, true).apply {
            setPadding(0, Ui.dp(activity, 10), 0, Ui.dp(activity, 4))
        }

    private fun edit(
        activity: Activity,
        hint: String,
        value: String,
        singleLine: Boolean
    ): EditText = Ui.editText(activity, hint, value).apply {
        isSingleLine = singleLine
        if (!singleLine) {
            gravity = Gravity.TOP
            minLines = 3
            setPadding(Ui.dp(activity, 12), Ui.dp(activity, 10), Ui.dp(activity, 12), Ui.dp(activity, 10))
        }
    }

    private fun simpleWatcher(after: () -> Unit) = object : android.text.TextWatcher {
        override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
        override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
        override fun afterTextChanged(s: android.text.Editable?) = after()
    }
}
