package httpx

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"reflect"
	"strconv"
	"strings"
	"sync"

	"github.com/gin-gonic/gin"
	"github.com/gin-gonic/gin/binding"
	"github.com/go-playground/validator/v10"
)

const maxBindBody = 1 << 20

// QueryInt reads an integer query parameter the way GoFrame filled int
// fields: missing or unparsable is 0, never an error.
func QueryInt(c *gin.Context, name string) int {
	n, err := strconv.Atoi(strings.TrimSpace(c.Query(name)))
	if err != nil {
		return 0
	}
	return n
}

var namesOnce sync.Once

// Bind fills req from the path (uri tags), the query string (form tags) and
// a JSON body (json tags), later sources overriding earlier ones as GoFrame
// merged them for HotGo, then validates it with Gin's validator (binding
// tags). The first failing field, in struct order, becomes a Validation
// error worded the way GoFrame worded it, since the mini program shows
// these texts verbatim.
//
// The body is read as JSON when it is an object, whatever the Content-Type,
// and ignored when it is not valid JSON, as GoFrame did.
func Bind(c *gin.Context, req any) error {
	namesOnce.Do(useWireNames)
	params := make(map[string][]string, len(c.Params))
	for _, p := range c.Params {
		params[p.Key] = []string{p.Value}
	}
	if err := binding.MapFormWithTag(req, params, "uri"); err != nil {
		return Validation(err.Error())
	}
	if err := binding.MapFormWithTag(req, c.Request.URL.Query(), "form"); err != nil {
		return Validation(err.Error())
	}
	if c.Request.Body != nil {
		raw, err := io.ReadAll(io.LimitReader(c.Request.Body, maxBindBody))
		if err == nil && strings.HasPrefix(strings.TrimSpace(string(raw)), "{") {
			_ = json.Unmarshal(raw, req)
		}
	}
	if err := binding.Validator.ValidateStruct(req); err != nil {
		return validationMessage(err)
	}
	return nil
}

// useWireNames makes validation errors name fields as the client sent them.
func useWireNames() {
	v, ok := binding.Validator.Engine().(*validator.Validate)
	if !ok {
		return
	}
	v.RegisterTagNameFunc(func(f reflect.StructField) string {
		for _, tag := range []string{"uri", "form", "json"} {
			if name, _, _ := strings.Cut(f.Tag.Get(tag), ","); name != "" && name != "-" {
				return name
			}
		}
		return f.Name
	})
}

func validationMessage(err error) error {
	var fields validator.ValidationErrors
	if !errors.As(err, &fields) || len(fields) == 0 {
		return Validation(err.Error())
	}
	f := fields[0]
	switch f.Tag() {
	case "required":
		return Validation(fmt.Sprintf("The %s field is required", f.Field()))
	case "max":
		return Validation(fmt.Sprintf("The %s value `%v` length must be equal or lesser than %s", f.Field(), f.Value(), f.Param()))
	case "oneof":
		return Validation(fmt.Sprintf("The %s value `%v` is not in acceptable range: %s", f.Field(), f.Value(), strings.ReplaceAll(f.Param(), " ", ",")))
	}
	return Validation(fmt.Sprintf("The %s value `%v` is invalid", f.Field(), f.Value()))
}
