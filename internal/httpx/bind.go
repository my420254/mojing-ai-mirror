package httpx

import (
	"errors"
	"reflect"
	"strings"

	"github.com/gin-gonic/gin/binding"
	"github.com/go-playground/locales/zh"
	ut "github.com/go-playground/universal-translator"
	"github.com/go-playground/validator/v10"
	"github.com/go-playground/validator/v10/non-standard/validators"
	zhtrans "github.com/go-playground/validator/v10/translations/zh"
)

// Requests are bound with Gin's ShouldBindUri, ShouldBindQuery and
// ShouldBindJSON. This file only configures Gin's validator: field names as
// they appear on the wire, the notblank rule, and go-playground's Chinese
// messages.
// 全局校验器与中文翻译器单例，在 init 中完成对 Gin 默认 binding.Validator 的增强配置。
var (
	validate   *validator.Validate
	translator ut.Translator
)

// init 在包加载时初始化 Gin 底层的 go-playground/validator：
// 1. 注册 wireName 提取器，使报错字段名与前端传入的 uri/form/json tag 保持一致而非 Go 结构体字段名；
// 2. 初始化中文（zh）翻译器并注册默认校验规则的中文翻译；
// 3. 注册非标准规则 "notblank"（拒绝纯空白字符）及其自定义中文模板 "{0}不能为空"。
func init() {
	v, ok := binding.Validator.Engine().(*validator.Validate)
	if !ok {
		panic("gin validator is not go-playground/validator")
	}
	validate = v
	// 让 ValidationError.Field() 返回协议层字段名（如 device_id），而不是 Go 字段名（如 DeviceID）。
	v.RegisterTagNameFunc(wireName)
	locale := zh.New()
	translator, _ = ut.New(locale, locale).GetTranslator("zh")
	if err := zhtrans.RegisterDefaultTranslations(v, translator); err != nil {
		panic(err)
	}
	// 注册 notblank 校验器：相比 required，notblank 会额外拒绝全空格字符串 "   "。
	if err := v.RegisterValidation("notblank", validators.NotBlank); err != nil {
		panic(err)
	}
	// 为 notblank 规则绑定中文翻译模板。
	if err := v.RegisterTranslation("notblank", translator,
		func(t ut.Translator) error { return t.Add("notblank", "{0}不能为空", false) },
		func(t ut.Translator, fe validator.FieldError) string { s, _ := t.T("notblank", fe.Field()); return s },
	); err != nil {
		panic(err)
	}
}

// wireName 按 uri -> form -> json 优先级从结构体 tag 中提取对外暴露的字段名；
// 忽略空值与 "-"（不序列化）标记，均不存在时退回 Go 字段名 f.Name。
func wireName(f reflect.StructField) string {
	for _, tag := range []string{"uri", "form", "json"} {
		if name, _, _ := strings.Cut(f.Tag.Get(tag), ","); name != "" && name != "-" {
			return name
		}
	}
	return f.Name
}

// BindError turns a ShouldBind* error into a ValidationFailed answer: the
// first failing rule, translated, or a generic message for a malformed body
// or a value of the wrong type.
// BindError 将 Gin 的 ShouldBind* 错误统一转换为 *httpx.Error（Kind="Validation Failed"）：
// - 若为 validator.ValidationErrors，仅提取第一条校验失败并用中文翻译器格式化（避免一次返回多条拼接噪音）；
// - 若为 JSON 语法错误或字段类型不匹配（如 string 传成 int），统一降级为通用提示 "请求参数格式错误"。
func BindError(err error) error {
	var fields validator.ValidationErrors
	if errors.As(err, &fields) && len(fields) > 0 {
		return Validation(fields[0].Translate(translator))
	}
	return Validation("请求参数格式错误")
}
