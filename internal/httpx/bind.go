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
var (
	validate   *validator.Validate
	translator ut.Translator
)

func init() {
	v, ok := binding.Validator.Engine().(*validator.Validate)
	if !ok {
		panic("gin validator is not go-playground/validator")
	}
	validate = v
	v.RegisterTagNameFunc(wireName)
	locale := zh.New()
	translator, _ = ut.New(locale, locale).GetTranslator("zh")
	if err := zhtrans.RegisterDefaultTranslations(v, translator); err != nil {
		panic(err)
	}
	if err := v.RegisterValidation("notblank", validators.NotBlank); err != nil {
		panic(err)
	}
	if err := v.RegisterTranslation("notblank", translator,
		func(t ut.Translator) error { return t.Add("notblank", "{0}不能为空", false) },
		func(t ut.Translator, fe validator.FieldError) string { s, _ := t.T("notblank", fe.Field()); return s },
	); err != nil {
		panic(err)
	}
}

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
func BindError(err error) error {
	var fields validator.ValidationErrors
	if errors.As(err, &fields) && len(fields) > 0 {
		return Validation(fields[0].Translate(translator))
	}
	return Validation("请求参数格式错误")
}
